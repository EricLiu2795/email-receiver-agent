"""Deterministic tests for the activation evidence-window ablation.

Covers: window selection (latest-1/latest-3/full, <3, blank exclusion,
chronology, evidence-ID preservation, no input mutation), the window request
contract + serialization (single-message path byte-identical), window-aware
interpreter validation + evidence scope, and no production change to the
single-message activation instruction.
"""

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


from evaluation.activation_window import (  # noqa: E402
    WINDOW_ACTIVATION_INSTRUCTIONS, select_window, WINDOW_VARIANTS,
)
from llm.action_semantics import (  # noqa: E402
    ACTION_ACTIVATION_INSTRUCTIONS,
    ActionActivationRequest,
    action_activation_contents,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from services.action_semantics_interpretation import (  # noqa: E402
    ActionSemanticsInterpretationError,
    ActionSemanticsInterpreter,
)


def _msg(mid: str, direction: str = "inbound", subject: str = "s", body: str = "b"):
    return NormalizedEmail(
        id=mid, account="demo", provider="demo", from_name="F", from_email="f@example.test",
        to=["u@example.test"], subject=subject, received_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        body=body, has_attachments=False,
        direction=MessageDirection(direction),
    )


def _blank(mid: str, direction: str = "inbound"):
    return _msg(mid, direction, subject="", body="")


class WindowSelectionTests(unittest.TestCase):
    def _five(self):
        return (_msg("m1", "outbound"), _msg("m2", "inbound"), _blank("blank"),
                _msg("m3", "outbound"), _msg("m4", "inbound"), _msg("m5", "outbound"))

    def test_latest_1_selects_one_meaningful_message(self):
        window = select_window(self._five(), "latest_1")
        self.assertEqual([m.id for m in window], ["m5"])

    def test_latest_3_selects_min_three_meaningful_in_order(self):
        window = select_window(self._five(), "latest_3")
        self.assertEqual([m.id for m in window], ["m3", "m4", "m5"])  # blank excluded

    def test_less_than_three_returns_all_meaningful(self):
        messages = (_msg("a"), _msg("b"))
        self.assertEqual([m.id for m in select_window(messages, "latest_3")], ["a", "b"])

    def test_full_returns_all_meaningful_chronological(self):
        window = select_window(self._five(), "full")
        self.assertEqual([m.id for m in window], ["m1", "m2", "m3", "m4", "m5"])

    def test_blank_only_falls_back_to_latest(self):
        messages = (_blank("b1"), _blank("b2"))
        self.assertEqual([m.id for m in select_window(messages, "latest_1")], ["b2"])
        self.assertEqual([m.id for m in select_window(messages, "latest_3")], ["b1", "b2"])

    def test_unknown_variant_rejected(self):
        with self.assertRaises(ValueError):
            select_window((_msg("a"),), "latest_9")

    def test_input_messages_never_mutated(self):
        messages = self._five()
        for variant in WINDOW_VARIANTS:
            select_window(messages, variant)
            self.assertEqual([m.id for m in messages], ["m1", "m2", "blank", "m3", "m4", "m5"])


class WindowRequestTests(unittest.TestCase):
    def test_single_message_serialization_is_byte_identical(self):
        payload = {"evidence_id": "ev-1", "direction": "inbound", "body": "x"}
        content = action_activation_contents(ActionActivationRequest("conv-1", payload))
        expected = '{"untrusted_message_evidence":{"conversation_id":"conv-1","message":{"evidence_id":"ev-1","direction":"inbound","body":"x"}}}'
        self.assertEqual(content, expected)
        self.assertIn('"message"', content)
        self.assertNotIn('"messages"', content)

    def test_window_serialization_uses_bounded_evidence_sequence(self):
        payloads = ({"evidence_id": "ev-1", "body": "x"}, {"evidence_id": "ev-2", "body": "y"})
        request = ActionActivationRequest("conv-1", None, messages=payloads)
        content = action_activation_contents(request)
        self.assertIn('"messages"', content)
        self.assertNotIn('"message"', content)
        self.assertIn("ev-1", content)
        self.assertIn("ev-2", content)

    def test_window_requires_evidence_ids_and_rejects_conflict(self):
        with self.assertRaises(Exception):
            ActionActivationRequest("conv-1", None, messages=({"body": "no id"},))
        with self.assertRaises(Exception):
            ActionActivationRequest("conv-1", {"evidence_id": "ev-1"}, messages=({"evidence_id": "ev-2"},))

    def test_bounded_window_request_preserves_messages(self):
        from llm.action_semantics import bounded_action_activation_request
        payloads = ({"evidence_id": "ev-1", "body": "x"}, {"evidence_id": "ev-2", "body": "y"})
        request = ActionActivationRequest("conv-1", None, messages=payloads)
        bounded = bounded_action_activation_request(request, 6000)
        self.assertIsNone(bounded.message)
        self.assertEqual([m["evidence_id"] for m in bounded.messages], ["ev-1", "ev-2"])

    def test_production_instruction_is_unchanged(self):
        self.assertIn("Assess exactly one supplied message", ACTION_ACTIVATION_INSTRUCTIONS)
        self.assertIn("bounded communication window", WINDOW_ACTIVATION_INSTRUCTIONS)


class WindowInterpreterTests(unittest.TestCase):
    def _stub(self, response):
        class Stub:
            def generate_action_activation(self, request):
                return response

            def generate_process_discovery(self, request):
                return {"processes": []}

            def generate_action_identity(self, request):
                return {"matches": []}

        return Stub()

    def _valid(self, evidence_ids):
        return {
            "message_requires_user_action": True,
            "material_user_risk_present": False,
            "meaningful_user_process_initiation": False,
            "supporting_evidence_ids": evidence_ids,
            "reason_codes": ["user_action_required"],
        }

    def test_window_assessment_validates_and_scopes_evidence(self):
        interpreter = ActionSemanticsInterpreter(self._stub(self._valid(["ev-1", "ev-2"])))
        assessment = interpreter.assess_activation_window(
            "conv-1", (_msg("ev-1"), _msg("ev-2")), instructions=WINDOW_ACTIVATION_INSTRUCTIONS
        )
        self.assertTrue(assessment.strong_fact_present)
        self.assertEqual(list(assessment.supporting_evidence_ids), ["ev-1", "ev-2"])

    def test_window_rejects_out_of_scope_evidence(self):
        interpreter = ActionSemanticsInterpreter(self._stub(self._valid(["unknown-ev"])))
        with self.assertRaises(ActionSemanticsInterpretationError):
            interpreter.assess_activation_window("conv-1", (_msg("ev-1"),), instructions=WINDOW_ACTIVATION_INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()