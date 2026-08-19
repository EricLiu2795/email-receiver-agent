"""Deterministic tests for the Process Discovery granularity ablation.

Covers: frozen baseline prompt (byte-identical to production), the experimental
prompt as baseline + bounded clarification with no case-specific vocabulary,
prompt hashes, discovery schema / activation / identity / lifecycle /
materialization contracts untouched, the instruction-injecting model wrapper,
one discovery repetition (including transport failure + usage), and
over/under-decomposition aggregation helpers.  No live provider calls.
"""

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


from evaluation.discovery_granularity import (  # noqa: E402
    BASELINE_DISCOVERY,
    DISCOVERY_CONDITIONS,
    GRANULARITY_DISCOVERY,
    GRANULARITY_DISCOVERY_INSTRUCTIONS,
    GRANULARITY_RULE,
    InstructionInjectingModel,
    aggregate,
    condition_hashes,
    discovery_spec,
    prompt_hash,
    run_one_discovery,
)
from llm.action_semantics import (  # noqa: E402
    PROCESS_DISCOVERY_INSTRUCTIONS,
    PROCESS_DISCOVERY_SCHEMA,
    ACTION_ACTIVATION_INSTRUCTIONS,
    ACTION_IDENTITY_INSTRUCTIONS,
)
from models.action_semantics import (  # noqa: E402
    ActivationReasonCode,
    NextStepOwner,
    ProcessTerminalStatus,
    ReplyCompleteness,
    ProcessAssessment,
    ActivationAssessment,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402


def _msg(mid: str, direction: str = "inbound", subject: str = "s", body: str = "b"):
    return NormalizedEmail(
        id=mid, account="demo", provider="demo", from_name="F", from_email="f@example.test",
        to=["u@example.test"], subject=subject, received_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        body=body, has_attachments=False, direction=MessageDirection(direction),
    )


def _case(case_id: str, activation: str, messages: tuple, expected_count: int = 1):
    from evaluation.action_dogfood.models import DogfoodCase, ExpectedAction
    from models.action import ActionLifecycleState, TransitionRecommendationKind
    expected = tuple(
        ExpectedAction(
            expected_action_id=f"A{i}", goal=f"goal {i}", resolution_description=f"resolved {i}",
            expected_lifecycle_state=ActionLifecycleState.NEEDS_USER_ACTION,
            expected_deadline=None, supporting_evidence_ids=(messages[0].id,),
            match_kind=TransitionRecommendationKind.NEW_ACTION,
        )
        for i in range(1, expected_count + 1)
    )
    return DogfoodCase(
        case_id=case_id, description=case_id, conversation_id="conv-" + case_id,
        messages=messages, initial_actions=(), expected_actions=expected,
        annotation_status="labeled", activation=activation,
    )


class _StubModel:
    """Stub provider model returning scripted discovery output."""

    def __init__(self, processes=None, fail=False):
        self.processes = processes if processes is not None else []
        self.fail = fail
        self.requests = []

    def generate_process_discovery(self, request):
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("boom")
        return {"processes": self.processes}

    def generate_action_activation(self, request):
        return {}

    def generate_action_identity(self, request):
        return {"matches": []}


class _ChargingModel(_StubModel):
    """Stub model that charges its client on each discovery call."""

    def __init__(self, processes=None, client=None):
        super().__init__(processes=processes)
        self.client = client

    def generate_process_discovery(self, request):
        if self.client is not None:
            self.client.usage_summary.prompt_tokens += 50
            self.client.usage_summary.completion_tokens += 7
        return super().generate_process_discovery(request)


class _UsageClient:
    def __init__(self, prompt_tokens, completion_tokens):
        self.usage_summary = _UsageSummary(prompt_tokens, completion_tokens)


class _UsageSummary:
    def __init__(self, prompt_tokens, completion_tokens):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


def _process_row(pid, goal="g"):
    return {
        "local_process_id": pid,
        "goal": goal,
        "resolution_condition": "rc",
        "terminal_status": "active",
        "next_step_owner": "user",
        "reply_completeness": "complete",
        "unresolved_requirements": [],
        "supporting_evidence_ids": ["m1"],
    }


class BaselinePromptTests(unittest.TestCase):
    def test_baseline_is_production_instructions(self):
        instructions, is_granularity = discovery_spec(BASELINE_DISCOVERY)
        self.assertIs(instructions, PROCESS_DISCOVERY_INSTRUCTIONS)
        self.assertFalse(is_granularity)

    def test_granularity_is_baseline_plus_bounded_rule(self):
        instructions, is_granularity = discovery_spec(GRANULARITY_DISCOVERY)
        self.assertTrue(is_granularity)
        self.assertTrue(instructions.startswith(PROCESS_DISCOVERY_INSTRUCTIONS))
        self.assertGreater(len(instructions), len(PROCESS_DISCOVERY_INSTRUCTIONS))
        self.assertNotEqual(instructions, PROCESS_DISCOVERY_INSTRUCTIONS)

    def test_no_case_specific_vocabulary_in_rule(self):
        banned = ["meter", "ceiling", "landlord", "water", "bge", "basement",
                  "utility", "maintenance", "leak", "repair"]
        for term in banned:
            self.assertNotIn(term.lower(), GRANULARITY_RULE.lower(),
                             f"granularity rule must not use case-specific term: {term}")

    def test_granularity_rule_covers_required_concepts(self):
        required = [
            "independently meaningful durable user goal",
            "independently observable resolution condition",
            "unresolved_requirements",
            "same incident",
            "same sender",
        ]
        for phrase in required:
            self.assertIn(phrase, GRANULARITY_DISCOVERY_INSTRUCTIONS)

    def test_conditions_cover_both(self):
        self.assertEqual(DISCOVERY_CONDITIONS, (BASELINE_DISCOVERY, GRANULARITY_DISCOVERY))

    def test_unknown_condition_rejected(self):
        with self.assertRaises(ValueError):
            discovery_spec("nope")


class PromptHashTests(unittest.TestCase):
    def test_hash_stability(self):
        self.assertEqual(prompt_hash("x"), prompt_hash("x"))
        self.assertEqual(len(prompt_hash("x")), 64)
        self.assertNotEqual(prompt_hash("a"), prompt_hash("b"))

    def test_condition_hashes_cover_all(self):
        hashes = condition_hashes()
        self.assertEqual(set(hashes), set(DISCOVERY_CONDITIONS))
        for condition in DISCOVERY_CONDITIONS:
            self.assertEqual(hashes[condition], prompt_hash(discovery_spec(condition)[0]))

    def test_baseline_hash_is_frozen_production(self):
        self.assertEqual(
            condition_hashes()[BASELINE_DISCOVERY],
            prompt_hash(PROCESS_DISCOVERY_INSTRUCTIONS),
        )


class FrozenContractTests(unittest.TestCase):
    def test_discovery_schema_unchanged(self):
        self.assertEqual(PROCESS_DISCOVERY_SCHEMA["type"], "object")
        self.assertIn("processes", PROCESS_DISCOVERY_SCHEMA["required"])
        props = PROCESS_DISCOVERY_SCHEMA["properties"]["processes"]["items"]["properties"]
        for field in ("local_process_id", "goal", "resolution_condition", "terminal_status",
                      "next_step_owner", "reply_completeness", "unresolved_requirements",
                      "supporting_evidence_ids"):
            self.assertIn(field, props)

    def test_activation_prompt_unchanged(self):
        # The granularity experiment must not touch activation semantics.
        self.assertNotIn("granularity", ACTION_ACTIVATION_INSTRUCTIONS)
        self.assertNotIn("unresolved_requirements", ACTION_ACTIVATION_INSTRUCTIONS)

    def test_identity_prompt_unchanged(self):
        self.assertNotIn("granularity", ACTION_IDENTITY_INSTRUCTIONS)

    def test_no_action_count_caps_introduced(self):
        # The granularity rule must not introduce counting/capping language.
        lowered = GRANULARITY_DISCOVERY_INSTRUCTIONS.lower()
        for phrase in ("cap", "at most one", "limit actions", "maximum"):
            self.assertNotIn(phrase, lowered)


class InstructionInjectingModelTests(unittest.TestCase):
    def test_injects_instructions_into_discovery_request(self):
        stub = _StubModel(processes=[_process_row("p1")])
        wrapper = InstructionInjectingModel(stub, GRANULARITY_DISCOVERY_INSTRUCTIONS)
        request = wrapper.generate_process_discovery(
            type("R", (), {"conversation_id": "c", "messages": ({"evidence_id": "m1"},),
                            "hydration": None})())
        self.assertEqual(len(stub.requests), 1)
        self.assertEqual(stub.requests[0].instructions, GRANULARITY_DISCOVERY_INSTRUCTIONS)
        self.assertEqual(request["processes"][0]["local_process_id"], "p1")

    def test_delegates_other_methods(self):
        stub = _StubModel(processes=[_process_row("p1")])
        wrapper = InstructionInjectingModel(stub, GRANULARITY_DISCOVERY_INSTRUCTIONS)
        self.assertEqual(wrapper.generate_action_activation(None), {})
        self.assertEqual(wrapper.generate_action_identity(None), {"matches": []})

    def test_exposes_client(self):
        stub = _StubModel()
        stub.client = _UsageClient(10, 2)
        wrapper = InstructionInjectingModel(stub, GRANULARITY_DISCOVERY_INSTRUCTIONS)
        self.assertIs(wrapper.client, stub.client)


class RunOneDiscoveryTests(unittest.TestCase):
    def _messages(self):
        return (_msg("m1", "outbound"), _msg("m2", "inbound"))

    def test_trace_records_processes_and_gold_count(self):
        stub = _StubModel(processes=[_process_row("p1"), _process_row("p2", "g2")])
        case = _case("c1", "active", self._messages(), expected_count=1)
        from services.action_semantics_interpretation import ActionSemanticsInterpreter
        interpreter = ActionSemanticsInterpreter(InstructionInjectingModel(stub, "instr"))
        trace = run_one_discovery(interpreter, case, case.messages, GRANULARITY_DISCOVERY, 0)
        self.assertEqual(trace["discovered_process_count"], 2)
        self.assertEqual(trace["gold_process_count"], 1)
        self.assertEqual(trace["gold_activation"], True)
        self.assertEqual(trace["processes"][0]["local_process_id"], "p1")
        self.assertIsNone(trace["provider_failure"])

    def test_transport_failure_recorded(self):
        stub = _StubModel(fail=True)
        case = _case("c1", "active", self._messages())
        from services.action_semantics_interpretation import ActionSemanticsInterpreter
        interpreter = ActionSemanticsInterpreter(InstructionInjectingModel(stub, "instr"))
        trace = run_one_discovery(interpreter, case, case.messages, BASELINE_DISCOVERY, 1)
        self.assertIsNone(trace["discovered_process_count"])
        self.assertEqual(trace["provider_failure"], "model_failure")

    def test_usage_delta_recorded(self):
        client = _UsageClient(prompt_tokens=50, completion_tokens=7)
        stub = _ChargingModel(processes=[], client=client)
        case = _case("c1", "active", self._messages())
        from services.action_semantics_interpretation import ActionSemanticsInterpreter
        interpreter = ActionSemanticsInterpreter(InstructionInjectingModel(stub, "instr"))
        trace = run_one_discovery(interpreter, case, case.messages, BASELINE_DISCOVERY, 0,
                                  client=client)
        self.assertEqual(trace["prompt_tokens"], 50)
        self.assertEqual(trace["completion_tokens"], 7)


class AggregateTests(unittest.TestCase):
    def _base(self, case_id, condition, count, gold, repetition=0, failure=None):
        return {
            "case_id": case_id, "condition": condition, "repetition": repetition,
            "message_count_supplied": 3, "gold_process_count": gold,
            "gold_activation": gold > 0, "processes": [],
            "discovered_process_count": count, "provider_failure": failure,
        }

    def test_over_decomposition_metric(self):
        traces = [
            self._base("a", BASELINE_DISCOVERY, 2, 1),
            self._base("a", BASELINE_DISCOVERY, 2, 1, repetition=1),
            self._base("b", BASELINE_DISCOVERY, 1, 1),
        ]
        result = aggregate(traces)[BASELINE_DISCOVERY]
        self.assertEqual(result["over_decomposition_rate"], 2 / 3)
        self.assertEqual(result["under_decomposition_rate"], 0.0)
        self.assertEqual(result["per_repetition_count_accuracy"], 1 / 3)
        over = next(row for row in result["cases"] if row["case_id"] == "a")
        self.assertTrue(over["over_decomposition"])
        self.assertFalse(over["under_decomposition"])
        self.assertEqual(over["majority_count"], 2)

    def test_under_decomposition_metric(self):
        traces = [
            self._base("a", GRANULARITY_DISCOVERY, 1, 2),
            self._base("a", GRANULARITY_DISCOVERY, 1, 2, repetition=1),
            self._base("a", GRANULARITY_DISCOVERY, 1, 2, repetition=2),
        ]
        result = aggregate(traces)[GRANULARITY_DISCOVERY]
        self.assertEqual(result["under_decomposition_rate"], 1.0)
        self.assertEqual(result["over_decomposition_rate"], 0.0)
        row = result["cases"][0]
        self.assertTrue(row["under_decomposition"])
        self.assertEqual(row["count_stable"], True)

    def test_count_stability(self):
        traces = [
            self._base("a", GRANULARITY_DISCOVERY, 2, 2),
            self._base("a", GRANULARITY_DISCOVERY, 2, 2, repetition=1),
            self._base("a", GRANULARITY_DISCOVERY, 1, 2, repetition=2),
        ]
        result = aggregate(traces)[GRANULARITY_DISCOVERY]
        self.assertEqual(result["count_stable_cases"], 0)
        row = result["cases"][0]
        self.assertFalse(row["count_stable"])
        self.assertEqual(row["per_repetition_counts"], [2, 2, 1])

    def test_failures_excluded_and_counted(self):
        traces = [
            self._base("a", GRANULARITY_DISCOVERY, None, 1, failure="runtimeerror"),
            self._base("b", GRANULARITY_DISCOVERY, 1, 1),
        ]
        result = aggregate(traces)[GRANULARITY_DISCOVERY]
        self.assertEqual(result["provider_failure_rate"], 0.5)
        self.assertEqual(result["per_repetition_count_accuracy"], 1.0)

    def test_aggregate_covers_both_conditions(self):
        traces = [
            self._base("a", BASELINE_DISCOVERY, 1, 1),
            self._base("a", GRANULARITY_DISCOVERY, 1, 1),
        ]
        result = aggregate(traces)
        self.assertEqual(set(result), set(DISCOVERY_CONDITIONS))


if __name__ == "__main__":
    unittest.main()
