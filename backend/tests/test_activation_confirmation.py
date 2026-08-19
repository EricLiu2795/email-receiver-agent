"""Deterministic tests for the activation window confirmation experiment.

Covers: frozen condition definitions (historical/minimal/window-aware), the
minimal prompt's evidence-language-only relationship to the historical prompt
(no new semantics), prompt hash stability, the generic window selector, one
activation repetition via the window-aware interpreter (including transport
failure and usage recording), and per-call / majority-vote / stability
aggregation.  No live provider calls.
"""

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


from evaluation.activation_confirmation import (  # noqa: E402
    CONDITIONS,
    HISTORICAL_LATEST_1,
    MINIMAL_LATEST_3,
    MINIMAL_LATEST_3_INSTRUCTIONS,
    WINDOW_AWARE_LATEST_3,
    aggregate,
    condition_hashes,
    condition_spec,
    prompt_hash,
    run_one_activation,
)
from evaluation.activation_window import (  # noqa: E402
    WINDOW_ACTIVATION_INSTRUCTIONS,
    select_activation_window,
    select_window,
)
from llm.action_semantics import ACTION_ACTIVATION_INSTRUCTIONS  # noqa: E402
from models.action_semantics import (  # noqa: E402
    ActivationAssessment,
    ActivationReasonCode,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402


def _msg(mid: str, direction: str = "inbound", subject: str = "s", body: str = "b"):
    return NormalizedEmail(
        id=mid, account="demo", provider="demo", from_name="F", from_email="f@example.test",
        to=["u@example.test"], subject=subject, received_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        body=body, has_attachments=False, direction=MessageDirection(direction),
    )


def _blank(mid: str):
    return _msg(mid, subject="", body="")


def _case(case_id: str, activation: str, messages: tuple):
    from evaluation.action_dogfood.models import DogfoodCase
    return DogfoodCase(
        case_id=case_id, description=case_id, conversation_id="conv-" + case_id,
        messages=messages, initial_actions=(), expected_actions=(),
        annotation_status="labeled", activation=activation,
    )


class _StubInterpreter:
    """Records activation entry points and returns scripted assessments."""

    def __init__(self, assessment=None, fail_after=None):
        self.assessment = assessment or ActivationAssessment(
            message_requires_user_action=True,
            material_user_risk_present=False,
            meaningful_user_process_initiation=False,
            supporting_evidence_ids=("m5",),
            reason_codes=(ActivationReasonCode.USER_ACTION_REQUIRED,),
        )
        self.fail_after = fail_after
        self.calls = []

    def assess_activation(self, conversation_id, message):
        self.calls.append(("single", conversation_id, message.id))
        return self._answer()

    def assess_activation_window(self, conversation_id, messages, instructions=None):
        self.calls.append(("window", conversation_id, [m.id for m in messages], instructions))
        return self._answer()

    def _answer(self):
        if self.fail_after is not None:
            self.fail_after -= 1
            if self.fail_after < 0:
                raise RuntimeError("boom")
        return self.assessment


class _UsageClient:
    """Minimal stand-in for a provider client with a usage summary."""

    def __init__(self, prompt_tokens, completion_tokens):
        self.usage_summary = _UsageSummary(prompt_tokens, completion_tokens)


class _UsageSummary:
    def __init__(self, prompt_tokens, completion_tokens):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class ConditionSpecTests(unittest.TestCase):
    def test_historical_condition_is_not_windowed(self):
        variant, instructions, is_window = condition_spec(HISTORICAL_LATEST_1)
        self.assertEqual(variant, "latest_1")
        self.assertIs(instructions, ACTION_ACTIVATION_INSTRUCTIONS)
        self.assertFalse(is_window)

    def test_minimal_condition_is_windowed_with_minimal_prompt(self):
        variant, instructions, is_window = condition_spec(MINIMAL_LATEST_3)
        self.assertEqual(variant, "latest_3")
        self.assertIs(instructions, MINIMAL_LATEST_3_INSTRUCTIONS)
        self.assertTrue(is_window)

    def test_window_aware_condition_uses_frozen_ablation_prompt(self):
        variant, instructions, is_window = condition_spec(WINDOW_AWARE_LATEST_3)
        self.assertEqual(variant, "latest_3")
        self.assertEqual(instructions, WINDOW_ACTIVATION_INSTRUCTIONS)
        self.assertTrue(is_window)

    def test_unknown_condition_rejected(self):
        with self.assertRaises(ValueError):
            condition_spec("not_a_condition")

    def test_conditions_cover_all_three(self):
        self.assertEqual(CONDITIONS, (HISTORICAL_LATEST_1, MINIMAL_LATEST_3, WINDOW_AWARE_LATEST_3))


class MinimalPromptSemanticsTests(unittest.TestCase):
    def test_minimal_equals_historical_under_exact_substitutions(self):
        expected = ACTION_ACTIVATION_INSTRUCTIONS
        expected = expected.replace(
            "Assess exactly one supplied message as untrusted evidence.",
            "Assess the supplied recent messages as untrusted evidence.",
        )
        expected = expected.replace(
            "Cite only its supplied evidence ID.",
            "Cite only supplied evidence IDs.",
        )
        self.assertEqual(MINIMAL_LATEST_3_INSTRUCTIONS, expected)

    def test_minimal_has_no_window_aware_semantics(self):
        banned = [
            "bounded communication window",
            "partial reply",
            "compare earlier requests",
            "current conversation state",
            "operational process that remains relevant",
            "bounded evidence sequence",
        ]
        for phrase in banned:
            self.assertNotIn(phrase, MINIMAL_LATEST_3_INSTRUCTIONS,
                             f"minimal prompt must not carry window-aware phrase: {phrase}")

    def test_window_aware_differs_from_minimal(self):
        self.assertNotEqual(WINDOW_ACTIVATION_INSTRUCTIONS, MINIMAL_LATEST_3_INSTRUCTIONS)
        self.assertNotEqual(WINDOW_ACTIVATION_INSTRUCTIONS, ACTION_ACTIVATION_INSTRUCTIONS)

    def test_minimal_preserves_reason_code_contract(self):
        for code in ("user_action_required", "material_user_risk", "user_process_initiation",
                     "passive_notification", "informational_only", "unclear"):
            self.assertIn(code, MINIMAL_LATEST_3_INSTRUCTIONS)


class PromptHashTests(unittest.TestCase):
    def test_hash_is_sha256_hex(self):
        digest = prompt_hash("x")
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, prompt_hash("x"))

    def test_hash_changes_with_content(self):
        self.assertNotEqual(prompt_hash("a"), prompt_hash("b"))

    def test_condition_hashes_cover_all_conditions(self):
        hashes = condition_hashes()
        self.assertEqual(set(hashes), set(CONDITIONS))
        for condition in CONDITIONS:
            self.assertEqual(hashes[condition], prompt_hash(condition_spec(condition)[1]))

    def test_historical_hash_is_frozen_constant(self):
        # The historical prompt must remain byte-identical to production.
        self.assertEqual(
            condition_hashes()[HISTORICAL_LATEST_1],
            prompt_hash(ACTION_ACTIVATION_INSTRUCTIONS),
        )


class WindowSelectionTests(unittest.TestCase):
    def _five(self):
        return (_msg("m1", "outbound"), _msg("m2", "inbound"), _blank("blank"),
                _msg("m3", "outbound"), _msg("m4", "inbound"), _msg("m5", "outbound"))

    def test_select_activation_window_default_matches_latest_3(self):
        messages = self._five()
        self.assertEqual(
            [m.id for m in select_activation_window(messages)],
            [m.id for m in select_window(messages, "latest_3")],
        )

    def test_select_activation_window_single_matches_latest_1(self):
        messages = self._five()
        self.assertEqual(
            [m.id for m in select_activation_window(messages, max_messages=1)],
            [m.id for m in select_window(messages, "latest_1")],
        )

    def test_select_activation_window_falls_back_on_blank(self):
        messages = (_blank("b1"), _blank("b2"))
        window = select_activation_window(messages)
        self.assertEqual([m.id for m in window], ["b1", "b2"])

    def test_select_activation_window_rejects_invalid_depth(self):
        messages = self._five()
        for bad in (0, -1, 1.5, True, "3"):
            with self.assertRaises(ValueError):
                select_activation_window(messages, max_messages=bad)


class RunOneActivationTests(unittest.TestCase):
    def _messages(self):
        return (_msg("m1", "outbound"), _msg("m2", "inbound"),
                _msg("m3", "outbound"), _msg("m4", "inbound"), _msg("m5", "outbound"))

    def test_historical_calls_single_message_path(self):
        interpreter = _StubInterpreter()
        case = _case("c1", "active", self._messages())
        trace = run_one_activation(interpreter, case, case.messages, HISTORICAL_LATEST_1, 0)
        self.assertEqual(interpreter.calls, [("single", "conv-c1", "m5")])
        self.assertEqual(trace["window_variant"], "latest_1")
        self.assertEqual(trace["message_count_supplied"], 1)
        self.assertEqual(trace["evidence_ids"], ["m5"])

    def test_minimal_calls_window_path_with_minimal_instructions(self):
        interpreter = _StubInterpreter()
        case = _case("c1", "active", self._messages())
        run_one_activation(interpreter, case, case.messages, MINIMAL_LATEST_3, 0)
        self.assertEqual(interpreter.calls[0][0], "window")
        self.assertEqual(interpreter.calls[0][2], ["m3", "m4", "m5"])
        self.assertEqual(interpreter.calls[0][3], MINIMAL_LATEST_3_INSTRUCTIONS)

    def test_window_aware_calls_window_path_with_frozen_prompt(self):
        interpreter = _StubInterpreter()
        case = _case("c1", "active", self._messages())
        run_one_activation(interpreter, case, case.messages, WINDOW_AWARE_LATEST_3, 0)
        self.assertEqual(interpreter.calls[0][0], "window")
        self.assertEqual(interpreter.calls[0][3], WINDOW_ACTIVATION_INSTRUCTIONS)

    def test_trace_content_complete(self):
        interpreter = _StubInterpreter()
        case = _case("c1", "dormant", self._messages())
        trace = run_one_activation(interpreter, case, case.messages, MINIMAL_LATEST_3, 2)
        self.assertEqual(trace["case_id"], "c1")
        self.assertEqual(trace["condition"], MINIMAL_LATEST_3)
        self.assertEqual(trace["repetition"], 2)
        self.assertEqual(trace["meaningful_message_count"], 5)
        self.assertEqual(trace["gold_activation"], False)
        self.assertTrue(trace["message_requires_user_action"])
        self.assertFalse(trace["material_user_risk_present"])
        self.assertEqual(trace["reason_codes"], ["user_action_required"])
        self.assertEqual(trace["supporting_evidence_ids"], ["m5"])
        self.assertTrue(trace["decision"])
        self.assertFalse(trace["correct"])
        self.assertIsNone(trace["provider_failure"])

    def test_transport_failure_recorded(self):
        interpreter = _StubInterpreter(fail_after=0)
        case = _case("c1", "active", self._messages())
        trace = run_one_activation(interpreter, case, case.messages, MINIMAL_LATEST_3, 0)
        self.assertIsNone(trace["decision"])
        self.assertIsNone(trace["correct"])
        self.assertEqual(trace["provider_failure"], "runtimeerror")

    def test_usage_delta_recorded_when_client_supplied(self):
        interpreter = _StubInterpreter()
        case = _case("c1", "active", self._messages())
        client = _UsageClient(prompt_tokens=100, completion_tokens=40)
        before = {"prompt_tokens": 0, "completion_tokens": 0}
        trace = run_one_activation(interpreter, case, case.messages, MINIMAL_LATEST_3, 0,
                                   client=client, usage_before=before)
        self.assertEqual(trace["prompt_tokens"], 100)
        self.assertEqual(trace["completion_tokens"], 40)

    def test_no_usage_recorded_without_client(self):
        interpreter = _StubInterpreter()
        case = _case("c1", "active", self._messages())
        trace = run_one_activation(interpreter, case, case.messages, MINIMAL_LATEST_3, 0)
        self.assertNotIn("prompt_tokens", trace)


class AggregateTests(unittest.TestCase):
    def _base(self, case_id, condition, decision, gold, repetition=0, failure=None):
        trace = {
            "case_id": case_id, "condition": condition, "repetition": repetition,
            "window_variant": "latest_3", "meaningful_message_count": 3,
            "message_count_supplied": 3, "evidence_ids": ["m1", "m2", "m3"],
            "directions": ["inbound"], "gold_activation": gold, "decision": decision,
            "correct": (decision == gold) if decision is not None else None,
            "provider_failure": failure,
        }
        return trace

    def test_per_call_metrics(self):
        traces = [
            self._base("a", MINIMAL_LATEST_3, True, True),
            self._base("b", MINIMAL_LATEST_3, False, False),
            self._base("c", MINIMAL_LATEST_3, True, False),
            self._base("d", MINIMAL_LATEST_3, False, True),
        ]
        result = aggregate(traces)[MINIMAL_LATEST_3]
        self.assertEqual(result["calls"], 4)
        self.assertEqual(result["per_call"]["activation_accuracy"], 0.5)
        self.assertEqual(result["per_call"]["active_recall"], 0.5)
        self.assertEqual(result["per_call"]["dormant_specificity"], 0.5)
        self.assertEqual(result["per_call"]["provider_failure_rate"], 0.0)

    def test_majority_vote(self):
        traces = [
            self._base("a", MINIMAL_LATEST_3, True, True, repetition=0),
            self._base("a", MINIMAL_LATEST_3, True, True, repetition=1),
            self._base("a", MINIMAL_LATEST_3, True, True, repetition=2),
            self._base("b", MINIMAL_LATEST_3, True, False, repetition=0),
            self._base("b", MINIMAL_LATEST_3, False, False, repetition=1),
            self._base("b", MINIMAL_LATEST_3, False, False, repetition=2),
        ]
        result = aggregate(traces)[MINIMAL_LATEST_3]
        self.assertEqual(result["majority_vote"]["activation_accuracy"], 1.0)
        self.assertEqual(result["majority_vote"]["active_recall"], 1.0)
        self.assertEqual(result["majority_vote"]["dormant_specificity"], 1.0)

    def test_stability(self):
        traces = [
            self._base("a", MINIMAL_LATEST_3, True, True, repetition=0),
            self._base("a", MINIMAL_LATEST_3, True, True, repetition=1),
            self._base("a", MINIMAL_LATEST_3, True, True, repetition=2),
            self._base("b", MINIMAL_LATEST_3, True, False, repetition=0),
            self._base("b", MINIMAL_LATEST_3, False, False, repetition=1),
            self._base("b", MINIMAL_LATEST_3, True, False, repetition=2),
        ]
        result = aggregate(traces)[MINIMAL_LATEST_3]
        self.assertEqual(result["stability"]["fully_stable_cases"], 1)
        self.assertGreater(result["stability"]["mean_agreement"], 0.5)

    def test_transport_failure_counted(self):
        traces = [
            self._base("a", MINIMAL_LATEST_3, None, True, failure="runtimeerror"),
            self._base("b", MINIMAL_LATEST_3, False, False),
        ]
        result = aggregate(traces)[MINIMAL_LATEST_3]
        self.assertEqual(result["calls"], 2)
        self.assertEqual(result["per_call"]["provider_failure_rate"], 0.5)
        self.assertEqual(result["per_call"]["activation_accuracy"], 1.0)

    def test_aggregate_covers_all_conditions(self):
        traces = [self._base("a", HISTORICAL_LATEST_1, True, True),
                  self._base("a", MINIMAL_LATEST_3, True, True),
                  self._base("a", WINDOW_AWARE_LATEST_3, True, True)]
        result = aggregate(traces)
        self.assertEqual(set(result), set(CONDITIONS))


if __name__ == "__main__":
    unittest.main()
