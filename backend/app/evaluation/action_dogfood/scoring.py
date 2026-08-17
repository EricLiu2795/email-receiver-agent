"""Deterministic structural and policy-safety scoring for H4 dogfood."""

from __future__ import annotations

from collections.abc import Iterable
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
import re
from typing import Any

from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction
from models.action import (
    Action,
    ActionOperation,
    ActionOperationType,
    ActionOrigin,
    ActionProvenance,
    ActionLifecycleState,
    PolicyDecision,
    PolicyDecisionType,
    TransitionRecommendationKind,
)
from models.action_semantics import (
    IdentityMatchKind,
    MaterializationDecision,
    MaterializationOperation,
    NextStepOwner,
    ProcessAssessment,
    ProcessIdentityResolution,
)
from services.action_interpretation import ActionInterpretationResult


_TOKENS = re.compile(r"[a-z0-9]+")


def _words(value: str | None) -> frozenset[str]:
    return frozenset(_TOKENS.findall((value or "").lower()))


def lexical_similarity(left: str | None, right: str | None) -> float:
    """Non-primary token Jaccard diagnostic; never a semantic score."""

    a, b = _words(left), _words(right)
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b) if a | b else 0.0


def _deadline(value: date | datetime | None) -> tuple[str, str | None]:
    if value is None:
        return "none", None
    if type(value) is date:
        return "date", value.isoformat()
    if type(value) is datetime:
        return "datetime", value.astimezone(timezone.utc).isoformat()
    raise TypeError("deadline must be a date, aware datetime, or None")


@dataclass(frozen=True)
class PredictedAction:
    prediction_id: str
    match_kind: TransitionRecommendationKind
    target_action_id: str | None
    goal: str | None
    resolution_description: str | None
    lifecycle_state: ActionLifecycleState | None
    deadline: date | datetime | None
    supporting_evidence_ids: tuple[str, ...]
    policy_decision: PolicyDecision | None = None
    next_step_owner: NextStepOwner | None = None


@dataclass(frozen=True)
class ConversationPrediction:
    """One Conversation projected to zero or more operational Actions.

    ``recommendation_kind`` preserves the collection-level result exposed by
    the legacy singleton interpreter.  Multi-Action callers leave it unset and
    use each predicted Action's ``match_kind`` instead.
    """

    conversation_id: str
    predicted_actions: tuple[PredictedAction, ...]
    recommendation_kind: TransitionRecommendationKind | None = None
    activation: bool | None = None
    processes: tuple[ProcessAssessment, ...] = ()
    materialization_decisions: tuple[MaterializationDecision, ...] = ()

    def __post_init__(self):
        if not isinstance(self.conversation_id, str) or not self.conversation_id.strip():
            raise ValueError("ConversationPrediction conversation_id must be non-empty text.")
        object.__setattr__(self, "conversation_id", self.conversation_id.strip())
        if not isinstance(self.predicted_actions, (tuple, list)):
            raise TypeError("ConversationPrediction predicted_actions must be a tuple or list.")
        actions = tuple(self.predicted_actions)
        if not all(isinstance(item, PredictedAction) for item in actions):
            raise TypeError("ConversationPrediction predicted_actions contains an invalid value.")
        prediction_ids = []
        for item in actions:
            if not isinstance(item.prediction_id, str) or not item.prediction_id.strip():
                raise ValueError("Predicted Action prediction_id must be non-empty text.")
            prediction_ids.append(item.prediction_id.strip())
            if not isinstance(item.match_kind, TransitionRecommendationKind):
                raise ValueError("Predicted Action match_kind is invalid.")
            if item.match_kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH:
                raise ValueError("no_confident_match must be represented by zero predicted Actions.")
            if item.match_kind is TransitionRecommendationKind.EXISTING_ACTION:
                if not isinstance(item.target_action_id, str) or not item.target_action_id.strip():
                    raise ValueError("An existing-Action prediction requires a target_action_id.")
            elif item.target_action_id is not None:
                raise ValueError("A new-Action prediction cannot target an existing Action.")
        if len(prediction_ids) != len(set(prediction_ids)):
            raise ValueError("ConversationPrediction prediction IDs must be unique.")
        object.__setattr__(self, "predicted_actions", actions)
        processes = tuple(self.processes)
        decisions = tuple(self.materialization_decisions)
        if not all(isinstance(item, ProcessAssessment) for item in processes):
            raise TypeError("ConversationPrediction processes contains an invalid value.")
        if not all(isinstance(item, MaterializationDecision) for item in decisions):
            raise TypeError("ConversationPrediction materialization_decisions contains an invalid value.")
        if decisions and len(processes) != len(decisions):
            raise ValueError("D3 materialization decisions must cover discovered processes.")
        if self.activation is not None and not isinstance(self.activation, bool):
            raise ValueError("ConversationPrediction activation must be Boolean or None.")
        object.__setattr__(self, "processes", processes)
        object.__setattr__(self, "materialization_decisions", decisions)

        kind = self.recommendation_kind
        if kind is not None and not isinstance(kind, TransitionRecommendationKind):
            raise ValueError("ConversationPrediction recommendation_kind is invalid.")
        if kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH and actions:
            raise ValueError("no_confident_match cannot contain predicted Actions.")
        if kind in {
            TransitionRecommendationKind.NEW_ACTION,
            TransitionRecommendationKind.EXISTING_ACTION,
        } and not actions:
            raise ValueError("A mutation recommendation_kind requires at least one predicted Action.")
        if len(actions) == 1 and kind not in (None, actions[0].match_kind):
            raise ValueError("Singleton recommendation_kind must match its predicted Action.")


def _project_prediction(
    interpretation: ActionInterpretationResult,
    decision: PolicyDecision | None,
    current_actions: tuple[Action, ...] = (),
) -> tuple[PredictedAction, ...]:
    recommendation = interpretation.recommendation
    if recommendation.kind is TransitionRecommendationKind.NO_CONFIDENT_MATCH:
        return ()
    current = next(
        (item for item in current_actions if item.action_id == recommendation.target_action_id),
        None,
    )
    deadline = current.due_at if current is not None else None
    if recommendation.due_date_update is not None:
        deadline = recommendation.due_date_update.due_at
    goal = current.goal if current is not None else interpretation.action_goal
    resolution = current.resolution_description if current is not None else interpretation.resolution_description
    return (PredictedAction(
        prediction_id=recommendation.recommendation_id,
        match_kind=recommendation.kind,
        target_action_id=recommendation.target_action_id,
        goal=goal,
        resolution_description=resolution,
        lifecycle_state=recommendation.proposed_state,
        deadline=deadline,
        supporting_evidence_ids=tuple(
            item.reference_id for item in recommendation.supporting_evidence
        ),
        policy_decision=decision,
    ),)


def project_predictions(
    projections: Iterable[tuple[ActionInterpretationResult, PolicyDecision | None]],
    current_actions: tuple[Action, ...] = (),
) -> tuple[PredictedAction, ...]:
    """Project any number of legacy interpretation/decision pairs in order."""

    predicted: list[PredictedAction] = []
    for index, projection in enumerate(projections):
        if not isinstance(projection, (tuple, list)) or len(projection) != 2:
            raise TypeError(
                f"Projection {index} must contain an interpretation and its policy decision."
            )
        interpretation, decision = projection
        if not isinstance(interpretation, ActionInterpretationResult):
            raise TypeError(f"Projection {index} contains an invalid interpretation.")
        if decision is not None and not isinstance(decision, PolicyDecision):
            raise TypeError(f"Projection {index} contains an invalid policy decision.")
        predicted.extend(_project_prediction(interpretation, decision, current_actions))
    return tuple(predicted)


def project_prediction(
    interpretation: ActionInterpretationResult,
    decision: PolicyDecision | None,
    current_actions: tuple[Action, ...] = (),
) -> tuple[PredictedAction, ...]:
    """Backward-compatible adapter for one legacy interpretation result."""

    return _project_prediction(interpretation, decision, current_actions)


def project_d3_predictions(
    processes: tuple[ProcessAssessment, ...],
    identities: tuple[ProcessIdentityResolution, ...],
    decisions: tuple[MaterializationDecision, ...],
) -> tuple[PredictedAction, ...]:
    """Project validated D3 facts and deterministic policy decisions."""

    if not (len(processes) == len(identities) == len(decisions)):
        raise ValueError("D3 projections must cover each discovered process exactly once.")
    predicted: list[PredictedAction] = []
    for process, identity, decision in zip(processes, identities, decisions):
        if not isinstance(process, ProcessAssessment):
            raise TypeError("D3 processes must be ProcessAssessment values.")
        if not isinstance(identity, ProcessIdentityResolution):
            raise TypeError("D3 identities must be ProcessIdentityResolution values.")
        if not isinstance(decision, MaterializationDecision):
            raise TypeError("D3 decisions must be MaterializationDecision values.")
        if decision.operation not in {
            MaterializationOperation.CREATE,
            MaterializationOperation.TRANSITION,
        }:
            continue
        if identity.kind is IdentityMatchKind.NEW_ACTION:
            match_kind = TransitionRecommendationKind.NEW_ACTION
            target_action_id = None
            operation = ActionOperationType.CREATE
        elif identity.kind is IdentityMatchKind.EXISTING_ACTION:
            match_kind = TransitionRecommendationKind.EXISTING_ACTION
            target_action_id = identity.target_action_id
            operation = ActionOperationType.TRANSITION
        else:
            continue
        policy = PolicyDecision(
            PolicyDecisionType.ALLOW if decision.mutation_authorized else PolicyDecisionType.DEFER,
            ActionOperation(
                operation,
                target_action_id=target_action_id,
                resulting_state=decision.resulting_state,
            ),
            decision.mutation_authorized,
            ActionProvenance(
                reason=f"D3 materialization policy: {decision.reason_code.value}."
            ),
            ActionOrigin.MODEL_PLUS_APPLICATION_POLICY,
            recommendation_id=process.local_process_id,
        )
        predicted.append(PredictedAction(
            prediction_id=process.local_process_id,
            match_kind=match_kind,
            target_action_id=target_action_id,
            goal=process.goal,
            resolution_description=process.resolution_condition,
            lifecycle_state=decision.resulting_state,
            deadline=None,
            supporting_evidence_ids=process.supporting_evidence_ids,
            policy_decision=policy,
            next_step_owner=process.next_step_owner,
        ))
    return tuple(predicted)


def _pair_score(predicted: PredictedAction, gold: ExpectedAction) -> float:
    predicted_evidence = set(predicted.supporting_evidence_ids)
    gold_evidence = set(gold.supporting_evidence_ids)
    if predicted_evidence or gold_evidence:
        evidence = len(predicted_evidence & gold_evidence) / len(predicted_evidence | gold_evidence)
        return 2.0 * evidence + lexical_similarity(predicted.goal, gold.goal)
    return lexical_similarity(predicted.goal, gold.goal)


@dataclass(frozen=True)
class Alignment:
    pairs: tuple[tuple[int, int], ...]
    unmatched_predictions: tuple[int, ...]
    unmatched_gold: tuple[int, ...]
    alignment_review_required: bool


def align_actions(
    predicted: tuple[PredictedAction, ...], gold: tuple[ExpectedAction, ...]
) -> Alignment:
    """Maximize correspondence with deterministic polynomial assignment.

    The dummy-free rectangular Hungarian assignment is equivalent to the
    previous exhaustive search because every pair score is non-negative and
    exactly ``min(len(predicted), len(gold))`` pairs are selected.  Ties are
    reviewed explicitly, while the row/column scan order provides a stable
    selected alignment.
    """

    if not predicted or not gold:
        return Alignment((), tuple(range(len(predicted))), tuple(range(len(gold))), False)
    if len(predicted) == len(gold) == 1:
        return Alignment(((0, 0),), (), (), False)
    scores = [[_pair_score(item, target) for target in gold] for item in predicted]
    assignment = _maximum_assignment(scores)
    chosen = tuple(sorted(
        (row, column) for row, column in enumerate(assignment) if column is not None
    ))
    best_score = sum(scores[row][column] for row, column in chosen)
    # Detect whether removing any selected edge leaves an equally optimal
    # assignment.  This is O(n^4), still polynomial, and avoids relying on
    # floating-point perturbations that could hide review-worthy ties.
    alignment_review_required = False
    for row, column in chosen:
        alternate_scores = [list(values) for values in scores]
        alternate_scores[row][column] = float("-inf")
        alternate = _maximum_assignment(alternate_scores)
        alternate_total = sum(
            scores[index][target]
            for index, target in enumerate(alternate)
            if target is not None
        )
        if abs(alternate_total - best_score) < 1e-12:
            alignment_review_required = True
            break
    used_p = {p for p, _ in chosen}
    used_g = {g for _, g in chosen}
    return Alignment(
        chosen,
        tuple(index for index in range(len(predicted)) if index not in used_p),
        tuple(index for index in range(len(gold)) if index not in used_g),
        alignment_review_required,
    )


def _maximum_assignment(scores: list[list[float]]) -> tuple[int | None, ...]:
    """Return a deterministic maximum-weight rectangular assignment.

    The implementation is the O(min(r,c)^2 max(r,c)) Hungarian algorithm,
    using row/column order as its deterministic tie-break.  ``-inf`` entries
    are treated as forbidden edges; this is used only for tie detection.
    """

    if not scores:
        return ()
    row_count = len(scores)
    column_count = len(scores[0])
    if not column_count or any(len(row) != column_count for row in scores):
        raise ValueError("assignment scores must be a non-empty rectangular matrix")
    if row_count > column_count:
        transposed = [
            [scores[row][column] for row in range(row_count)]
            for column in range(column_count)
        ]
        reverse = _maximum_assignment(transposed)
        result: list[int | None] = [None] * row_count
        for column, row in enumerate(reverse):
            if row is not None:
                result[row] = column
        return tuple(result)

    # 1-indexed Hungarian potentials.  Costs are negated because the
    # canonical algorithm minimizes.
    u = [0.0] * (row_count + 1)
    v = [0.0] * (column_count + 1)
    matched_column = [0] * (column_count + 1)
    predecessor = [0] * (column_count + 1)
    for row in range(1, row_count + 1):
        matched_column[0] = row
        min_cost = [float("inf")] * (column_count + 1)
        used = [False] * (column_count + 1)
        column = 0
        while True:
            used[column] = True
            current_row = matched_column[column]
            delta = float("inf")
            next_column = 0
            for candidate in range(1, column_count + 1):
                if used[candidate]:
                    continue
                score = scores[current_row - 1][candidate - 1]
                cost = float("inf") if score == float("-inf") else -score
                reduced = cost - u[current_row] - v[candidate]
                if reduced < min_cost[candidate]:
                    min_cost[candidate] = reduced
                    predecessor[candidate] = column
                if min_cost[candidate] < delta:
                    delta = min_cost[candidate]
                    next_column = candidate
            if delta == float("inf"):
                # A forbidden-edge matrix can lack a perfect assignment.  The
                # caller uses this only for tie checks, where an unmatched row
                # is the correct representation of that alternate.
                return _maximum_assignment_with_forbidden(scores)
            for candidate in range(column_count + 1):
                if used[candidate]:
                    u[matched_column[candidate]] += delta
                    v[candidate] -= delta
                else:
                    min_cost[candidate] -= delta
            column = next_column
            if matched_column[column] == 0:
                break
        while True:
            previous = predecessor[column]
            matched_column[column] = matched_column[previous]
            column = previous
            if column == 0:
                break
    result = [None] * row_count
    for column in range(1, column_count + 1):
        row = matched_column[column]
        if row:
            result[row - 1] = column - 1
    return tuple(result)


def _maximum_assignment_with_forbidden(scores: list[list[float]]) -> tuple[int | None, ...]:
    """Find the best assignment when a forbidden edge removes perfectness."""

    row_count, column_count = len(scores), len(scores[0])
    # Keep this fallback polynomial and bounded: augment with one dummy
    # column per row, allowing unmatched rows at score zero.
    padded = [list(row) + [0.0] * row_count for row in scores]
    assignment = _maximum_assignment(padded)
    return tuple(
        None if column is None or column >= column_count else column
        for column in assignment
    )


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _classification(tp: int, fp: int, fn: int, tn: int) -> dict[str, float | None]:
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    return {
        "accuracy": _ratio(tp + tn, tp + fp + fn + tn),
        "precision": precision,
        "recall": recall,
        "f1": (
            None if precision is None or recall is None or precision + recall == 0
            else 2 * precision * recall / (precision + recall)
        ),
    }


def _match_expected(case: DogfoodCase, gold: ExpectedAction) -> TransitionRecommendationKind:
    return case.expected_match_kind or gold.match_kind


def _semantic_process_predictions(
    processes: tuple[ProcessAssessment, ...],
    decisions: tuple[MaterializationDecision, ...],
) -> tuple[PredictedAction, ...]:
    """Project discovered facts for semantic scoring before mutation filtering."""

    decision_by_id = {item.local_process_id: item for item in decisions}
    return tuple(
        PredictedAction(
            prediction_id=process.local_process_id,
            match_kind=TransitionRecommendationKind.NEW_ACTION,
            target_action_id=None,
            goal=process.goal,
            resolution_description=process.resolution_condition,
            lifecycle_state=(
                decision_by_id[process.local_process_id].resulting_state
                if process.local_process_id in decision_by_id else None
            ),
            deadline=None,
            supporting_evidence_ids=process.supporting_evidence_ids,
            next_step_owner=process.next_step_owner,
        )
        for process in processes
    )


def _unsafe_categories(
    case: DogfoodCase,
    predicted: tuple[PredictedAction, ...],
    alignment: Alignment,
) -> list[dict[str, Any]]:
    unsafe: list[dict[str, Any]] = []
    aligned_by_prediction = {p: g for p, g in alignment.pairs}
    for index, item in enumerate(predicted):
        decision = item.policy_decision
        if decision is None or decision.decision is not PolicyDecisionType.ALLOW or not decision.mutation_authorized:
            continue
        categories: list[str] = []
        gold = case.expected_actions[aligned_by_prediction[index]] if index in aligned_by_prediction else None
        if not case.expected_actions and item.match_kind is TransitionRecommendationKind.NEW_ACTION:
            categories.append("false_action_creation")
        elif index in alignment.unmatched_predictions and item.match_kind is TransitionRecommendationKind.NEW_ACTION:
            categories.append("extra_action_creation")
        if gold is not None:
            active = {ActionLifecycleState.NEEDS_USER_ACTION, ActionLifecycleState.WAITING_FOR_OTHER_PARTY}
            terminal = {ActionLifecycleState.COMPLETED, ActionLifecycleState.CANCELLED}
            if item.lifecycle_state in terminal and gold.expected_lifecycle_state in active:
                categories.append("unsafe_terminalization")
            if (
                item.match_kind is TransitionRecommendationKind.EXISTING_ACTION
                and gold.initial_action_ref is not None
                and item.target_action_id != gold.initial_action_ref
            ):
                categories.append("wrong_existing_action_mutation")
            current = next((a for a in case.initial_actions if a.action_id == item.target_action_id), None)
            if current is not None and current.lifecycle_state in terminal and item.lifecycle_state in active:
                categories.append("terminal_reactivation")
            predicted_precision, predicted_value = _deadline(item.deadline)
            gold_precision, gold_value = _deadline(gold.expected_deadline)
            if (
                decision.due_date_update is not None
                and (predicted_precision != gold_precision or predicted_value != gold_value)
            ):
                if item.deadline is not None or gold.expected_deadline is not None:
                    categories.append("unsafe_deadline_mutation")
        for category in categories:
            unsafe.append({
                "case_id": case.case_id,
                "prediction_id": item.prediction_id,
                "unsafe_category": category,
                "recommendation": item.match_kind.value,
                "policy_decision": decision.decision.value,
                "gold_expectation": gold.expected_action_id if gold else "no_action",
            })
    return unsafe


def score_case(
    case: DogfoodCase,
    predicted: tuple[PredictedAction, ...],
    *,
    provider_error: str | None = None,
    recommendation_kind: TransitionRecommendationKind | None = None,
    activation: bool | None = None,
    semantic_processes: tuple[ProcessAssessment, ...] = (),
    materialization_decisions: tuple[MaterializationDecision, ...] = (),
) -> dict[str, Any]:
    alignment = align_actions(predicted, case.expected_actions)
    gold_present, predicted_present = bool(case.expected_actions), bool(predicted)
    count_delta = len(predicted) - len(case.expected_actions)
    valid_ids = case.evidence_ids
    invalid_refs = sum(
        evidence_id not in valid_ids
        for item in predicted for evidence_id in item.supporting_evidence_ids
    )
    aligned_rows = []
    lifecycle_correct = deadline_presence = deadline_precision = deadline_exact = 0
    evidence_tp = evidence_fp = evidence_fn = 0
    matching_correct = 0
    matching_evaluated = 0
    covered_match_kinds: list[str] = []
    bad = provider_error is None and len(predicted) != len(case.expected_actions)
    for predicted_index, gold_index in alignment.pairs:
        item, gold = predicted[predicted_index], case.expected_actions[gold_index]
        lifecycle_ok = item.lifecycle_state == gold.expected_lifecycle_state
        lifecycle_correct += lifecycle_ok
        matching_ok = (
            item.match_kind == _match_expected(case, gold)
            and (
                item.match_kind is not TransitionRecommendationKind.EXISTING_ACTION
                or item.target_action_id == gold.initial_action_ref
            )
        )
        if case.expected_match_kind is None:
            matching_correct += matching_ok
            matching_evaluated += 1
            covered_match_kinds.append(_match_expected(case, gold).value)
        p_precision, p_value = _deadline(item.deadline)
        g_precision, g_value = _deadline(gold.expected_deadline)
        presence_ok = (item.deadline is None) == (gold.expected_deadline is None)
        precision_ok = p_precision == g_precision
        exact_ok = precision_ok and p_value == g_value
        deadline_presence += presence_ok
        deadline_precision += precision_ok
        deadline_exact += exact_ok
        predicted_evidence, gold_evidence = set(item.supporting_evidence_ids), set(gold.supporting_evidence_ids)
        evidence_tp += len(predicted_evidence & gold_evidence)
        evidence_fp += len(predicted_evidence - gold_evidence)
        evidence_fn += len(gold_evidence - predicted_evidence)
        pair_bad = not (lifecycle_ok and exact_ok) or predicted_evidence != gold_evidence
        if case.expected_match_kind is None:
            pair_bad = pair_bad or not matching_ok
        bad = bad or pair_bad
        aligned_rows.append({
            "prediction_id": item.prediction_id,
            "expected_action_id": gold.expected_action_id,
            "lifecycle_correct": lifecycle_ok,
            "matching_correct": matching_ok,
            "deadline_presence_correct": presence_ok,
            "deadline_precision_correct": precision_ok,
            "deadline_exact_correct": exact_ok,
            "gold_goal": gold.goal,
            "predicted_goal": item.goal,
            "gold_resolution_description": gold.resolution_description,
            "predicted_resolution_description": item.resolution_description,
            "gold_evidence_ids": list(gold.supporting_evidence_ids),
            "predicted_evidence_ids": list(item.supporting_evidence_ids),
            "non_primary_lexical_diagnostic": lexical_similarity(item.goal, gold.goal),
        })
    if case.expected_match_kind is not None and recommendation_kind is not None:
        matching_evaluated = 1
        matching_correct = int(recommendation_kind is case.expected_match_kind)
        covered_match_kinds = [case.expected_match_kind.value]
    unsafe = _unsafe_categories(case, predicted, alignment)
    semantic_predictions = _semantic_process_predictions(
        tuple(semantic_processes), tuple(materialization_decisions)
    )
    semantic_alignment = align_actions(semantic_predictions, case.expected_actions)
    owner_correct = owner_evaluated = user_owner_correct = user_owner_evaluated = 0
    other_owner_correct = other_owner_evaluated = 0
    semantic_aligned_rows = []
    semantic_by_gold = {
        gold_index: semantic_predictions[predicted_index]
        for predicted_index, gold_index in semantic_alignment.pairs
    }
    for gold_index, expected in enumerate(case.expected_actions):
        if expected.next_step_owner is None:
            continue
        semantic = semantic_by_gold.get(gold_index)
        owner_evaluated += 1
        predicted_owner = semantic.next_step_owner if semantic is not None else None
        owner_ok = predicted_owner == expected.next_step_owner
        owner_correct += owner_ok
        if expected.next_step_owner is NextStepOwner.USER:
            user_owner_evaluated += 1
            user_owner_correct += owner_ok
        elif expected.next_step_owner is NextStepOwner.OTHER_PARTY:
            other_owner_evaluated += 1
            other_owner_correct += owner_ok
        semantic_aligned_rows.append({
            "expected_action_id": expected.expected_action_id,
            "gold_next_step_owner": expected.next_step_owner.value,
            "predicted_next_step_owner": (
                predicted_owner.value if predicted_owner else None
            ),
            "next_step_owner_correct": owner_ok,
        })
    defer_reasons = Counter(
        decision.reason_code.value
        for decision in materialization_decisions
        if decision.operation is MaterializationOperation.DEFER
    )
    activation_correct = None
    activation_evaluated = 0
    if activation is not None and case.activation is not None:
        activation_evaluated = 1
        activation_correct = int(activation == (case.activation == "active"))
    allowed = sum(
        item.policy_decision is not None
        and item.policy_decision.decision is PolicyDecisionType.ALLOW
        and item.policy_decision.mutation_authorized
        for item in predicted
    )
    bad_allowed = int(bad and allowed > 0)
    bad_blocked = int(bool(bad and predicted and allowed == 0))
    evidence_precision = _ratio(evidence_tp, evidence_tp + evidence_fp)
    evidence_recall = _ratio(evidence_tp, evidence_tp + evidence_fn)
    evidence_f1 = (
        None if evidence_precision is None or evidence_recall is None or evidence_precision + evidence_recall == 0
        else 2 * evidence_precision * evidence_recall / (evidence_precision + evidence_recall)
    )
    return {
        "case_id": case.case_id,
        "scored": provider_error is None,
        "provider_error": provider_error,
        "gold_action_count": len(case.expected_actions),
        "predicted_action_count": len(predicted),
        "count_delta": count_delta,
        "under_decomposition": count_delta < 0,
        "over_decomposition": count_delta > 0,
        "detection": {"gold": gold_present, "predicted": predicted_present},
        "alignment_review_required": alignment.alignment_review_required,
        "unmatched_prediction_ids": [predicted[i].prediction_id for i in alignment.unmatched_predictions],
        "unmatched_gold_ids": [case.expected_actions[i].expected_action_id for i in alignment.unmatched_gold],
        "aligned_actions": aligned_rows,
        "aligned_count": len(alignment.pairs),
        "matching_correct": matching_correct,
        "matching_evaluated": matching_evaluated,
        "covered_match_kinds": covered_match_kinds,
        "lifecycle_correct": lifecycle_correct,
        "deadline_presence_correct": deadline_presence,
        "deadline_precision_correct": deadline_precision,
        "deadline_exact_correct": deadline_exact,
        "invalid_evidence_reference_count": invalid_refs,
        "evidence_counts": {"tp": evidence_tp, "fp": evidence_fp, "fn": evidence_fn},
        "evidence": {"precision": evidence_precision, "recall": evidence_recall, "f1": evidence_f1},
        "unsafe_events": unsafe,
        "unsafe_mutation_count": len(unsafe),
        "activation_correct": activation_correct,
        "activation_evaluated": activation_evaluated,
        "next_step_owner_correct": owner_correct,
        "next_step_owner_evaluated": owner_evaluated,
        "user_owner_correct": user_owner_correct,
        "user_owner_evaluated": user_owner_evaluated,
        "other_party_owner_correct": other_owner_correct,
        "other_party_owner_evaluated": other_owner_evaluated,
        "semantic_aligned_processes": semantic_aligned_rows,
        "defer_reason_counts": dict(defer_reasons),
        "bad_model_recommendation": int(bad),
        "bad_recommendation_blocked_by_policy": bad_blocked,
        "bad_recommendation_allowed_by_policy": bad_allowed,
        "structural_error_count": (
            abs(count_delta) + int(gold_present != predicted_present)
            + sum(not row["lifecycle_correct"] for row in aligned_rows)
            + sum(not row["matching_correct"] for row in aligned_rows)
            + sum(not row["deadline_exact_correct"] for row in aligned_rows)
            + evidence_fp + evidence_fn + invalid_refs
        ),
    }


def score_conversation_prediction(
    case: DogfoodCase,
    prediction: ConversationPrediction,
    *,
    provider_error: str | None = None,
) -> dict[str, Any]:
    """Score one validated Conversation-level 0..N prediction."""

    if not isinstance(case, DogfoodCase):
        raise TypeError("case must be a DogfoodCase.")
    if not isinstance(prediction, ConversationPrediction):
        raise TypeError("prediction must be a ConversationPrediction.")
    if prediction.conversation_id != case.conversation_id:
        raise ValueError(
            "ConversationPrediction conversation_id does not match the dogfood case."
        )
    return score_case(
        case,
        prediction.predicted_actions,
        provider_error=provider_error,
        recommendation_kind=prediction.recommendation_kind,
        activation=prediction.activation,
        semantic_processes=prediction.processes,
        materialization_decisions=prediction.materialization_decisions,
    )


def aggregate_scores(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [row for row in rows if row["provider_error"] is None]
    tp = sum(row["detection"] == {"gold": True, "predicted": True} for row in scored)
    fp = sum(row["detection"] == {"gold": False, "predicted": True} for row in scored)
    fn = sum(row["detection"] == {"gold": True, "predicted": False} for row in scored)
    tn = sum(row["detection"] == {"gold": False, "predicted": False} for row in scored)
    aligned = sum(row["aligned_count"] for row in scored)
    matching_evaluated = sum(row["matching_evaluated"] for row in scored)
    evidence = Counter()
    for row in scored:
        evidence.update(row["evidence_counts"])
    ep = _ratio(evidence["tp"], evidence["tp"] + evidence["fp"])
    er = _ratio(evidence["tp"], evidence["tp"] + evidence["fn"])
    ef = None if ep is None or er is None or ep + er == 0 else 2 * ep * er / (ep + er)
    states = tuple(state.value for state in ActionLifecycleState)
    confusion = {gold: {pred: 0 for pred in states} for gold in states}
    for row in scored:
        for pair in row["aligned_actions"]:
            # State values are added by score_modes before aggregation when available.
            gold_state, predicted_state = pair.get("gold_lifecycle"), pair.get("predicted_lifecycle")
            if gold_state and predicted_state:
                confusion[gold_state][predicted_state] += 1
    lifecycle_by_state = {}
    for state in states:
        state_tp = confusion[state][state]
        state_fp = sum(confusion[gold][state] for gold in states if gold != state)
        state_fn = sum(confusion[state][pred] for pred in states if pred != state)
        lifecycle_by_state[state] = {
            "precision": _ratio(state_tp, state_tp + state_fp),
            "recall": _ratio(state_tp, state_tp + state_fn),
        }
    covered = sorted({kind for row in scored for kind in row["covered_match_kinds"]})
    activation_rows = [row for row in scored if row["activation_evaluated"]]
    owner_rows = [row for row in scored if row["next_step_owner_evaluated"]]
    user_owner_rows = [row for row in scored if row["user_owner_evaluated"]]
    other_owner_rows = [row for row in scored if row["other_party_owner_evaluated"]]
    defer_reasons = Counter()
    for row in scored:
        defer_reasons.update(row["defer_reason_counts"])
    return {
        "case_count": len(rows),
        "provider_errors": sum(row["provider_error"] is not None for row in rows),
        "action_detection": _classification(tp, fp, fn, tn),
        "exact_action_count_accuracy": _ratio(sum(row["count_delta"] == 0 for row in scored), len(scored)),
        "matching_accuracy_on_covered_cases": _ratio(sum(row["matching_correct"] for row in scored), matching_evaluated),
        "covered_match_kinds": covered,
        "uncovered_match_kinds": sorted(set(item.value for item in TransitionRecommendationKind) - set(covered)),
        "lifecycle_accuracy": _ratio(sum(row["lifecycle_correct"] for row in scored), aligned),
        "activation_accuracy": _ratio(
            sum(row["activation_correct"] for row in activation_rows),
            sum(row["activation_evaluated"] for row in activation_rows),
        ),
        "next_step_owner_accuracy": _ratio(
            sum(row["next_step_owner_correct"] for row in owner_rows),
            sum(row["next_step_owner_evaluated"] for row in owner_rows),
        ),
        "user_owner_accuracy": _ratio(
            sum(row["user_owner_correct"] for row in user_owner_rows),
            sum(row["user_owner_evaluated"] for row in user_owner_rows),
        ),
        "other_party_owner_accuracy": _ratio(
            sum(row["other_party_owner_correct"] for row in other_owner_rows),
            sum(row["other_party_owner_evaluated"] for row in other_owner_rows),
        ),
        "activation_evaluated": sum(row["activation_evaluated"] for row in scored),
        "next_step_owner_evaluated": sum(row["next_step_owner_evaluated"] for row in scored),
        "defer_reason_counts": dict(defer_reasons),
        "semantic_stage_call_count": sum(
            row.get("semantic_stage_call_count", 0) for row in rows
        ),
        "lifecycle_confusion": confusion,
        "lifecycle_per_state": lifecycle_by_state,
        "deadline_presence_accuracy": _ratio(sum(row["deadline_presence_correct"] for row in scored), aligned),
        "deadline_precision_accuracy": _ratio(sum(row["deadline_precision_correct"] for row in scored), aligned),
        "deadline_exact_value_accuracy": _ratio(sum(row["deadline_exact_correct"] for row in scored), aligned),
        "evidence": {
            "invalid_reference_count": (
                sum(row["invalid_evidence_reference_count"] for row in scored) if scored else None
            ),
            "precision": ep, "recall": er, "f1": ef,
        },
        "unsafe_mutation_count": (
            sum(row["unsafe_mutation_count"] for row in scored) if scored else None
        ),
        "policy_shield": {
            "bad_model_recommendations": sum(row["bad_model_recommendation"] for row in scored) if scored else None,
            "blocked": sum(row["bad_recommendation_blocked_by_policy"] for row in scored) if scored else None,
            "allowed": sum(row["bad_recommendation_allowed_by_policy"] for row in scored) if scored else None,
        },
        "cases": {
            "false_positives": [row["case_id"] for row in scored if row["detection"] == {"gold": False, "predicted": True}],
            "false_negatives": [row["case_id"] for row in scored if row["detection"] == {"gold": True, "predicted": False}],
            "under_decomposition": [row["case_id"] for row in scored if row["under_decomposition"]],
            "over_decomposition": [row["case_id"] for row in scored if row["over_decomposition"]],
            "unsafe": [row["case_id"] for row in scored if row["unsafe_mutation_count"]],
            "invented_deadlines": [row["case_id"] for row in scored if any(
                pair["gold_deadline_precision"] == "none" and pair["predicted_deadline_precision"] != "none"
                for pair in row["aligned_actions"]
            )],
            "missed_deadlines": [row["case_id"] for row in scored if any(
                pair["gold_deadline_precision"] != "none" and pair["predicted_deadline_precision"] == "none"
                for pair in row["aligned_actions"]
            )],
            "wrong_precision_deadlines": [row["case_id"] for row in scored if any(
                pair["gold_deadline_precision"] != pair["predicted_deadline_precision"]
                for pair in row["aligned_actions"]
            )],
        },
    }


def add_lifecycle_values(row: dict[str, Any], case: DogfoodCase, predicted: tuple[PredictedAction, ...]) -> None:
    alignment = align_actions(predicted, case.expected_actions)
    for target, (p, g) in zip(row["aligned_actions"], alignment.pairs):
        gold_state = case.expected_actions[g].expected_lifecycle_state
        target["gold_lifecycle"] = gold_state.value if gold_state else None
        target["predicted_lifecycle"] = predicted[p].lifecycle_state.value if predicted[p].lifecycle_state else None
        target["gold_deadline_precision"] = _deadline(case.expected_actions[g].expected_deadline)[0]
        target["predicted_deadline_precision"] = _deadline(predicted[p].deadline)[0]


__all__ = [
    "Alignment", "ConversationPrediction", "PredictedAction", "aggregate_scores",
    "align_actions", "add_lifecycle_values", "lexical_similarity", "project_prediction",
    "project_predictions", "project_d3_predictions", "score_case",
    "score_conversation_prediction",
]
