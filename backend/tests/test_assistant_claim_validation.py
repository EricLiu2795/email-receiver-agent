"""Offline R3B contracts, validation and real-retrieval graph integration."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from langchain_core.messages import AIMessage, ToolMessage
from pydantic import ValidationError

from assistant.claim_contract import (Claim, EvidenceItem, GroundedEvidencePacket, ProposedAnswer,
                                      build_packet, validate_answer, validate_claim)
from assistant.claim_runtime import REPORTER_INSTRUCTION
from assistant.claim_service import ClaimValidatedAssistantService
from assistant.retrieval import AssistantRetrievalService
from assistant.service import SYSTEM_INSTRUCTION
from evaluation.assistant_eval.runner import run_case, OfflineModel
from test_tool_grounded_assistant import seed_assistant_fixture, database_snapshot, tool_call
from test_assistant_langgraph import ScriptedChatModel, NOW


def packet(*items):
    return GroundedEvidencePacket(user_question="What happened?", current_utc_date="2026-09-08",
                                  evidence=list(items), retrieval_complete=True, limitations=[])


def evidence(kind="action", id="a", **record):
    return EvidenceItem(evidence_id=f"{kind}:{id}", evidence_type=kind, source_id=id, record=record)


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.action = evidence(state="completed", updated_at="2026-09-04T00:00:00Z")

    def check(self, text, *items, ids=None):
        return validate_claim(Claim(text=text, evidence_ids=ids if ids is not None else [i.evidence_id for i in items]), packet(*items))

    def test_packet_and_proposal_roundtrip(self):
        value = packet(self.action)
        self.assertEqual(value, GroundedEvidencePacket.model_validate_json(value.model_dump_json()))
        proposal = ProposedAnswer(claims=[Claim(text="Completed.", evidence_ids=["action:a"])], answer_text="Completed.", uncertainty=None)
        self.assertEqual(ProposedAnswer.model_validate_json(proposal.model_dump_json()), proposal)

    def test_contract_rejects_unknown_fields(self):
        with self.assertRaises(ValidationError):
            Claim(text="hi", evidence_ids=[], sql="select *")

    def test_valid_and_nonexistent_ids(self):
        self.assertTrue(self.check("The Action is completed.", self.action).accepted)
        self.assertIn("unknown_evidence", self.check("Completed.", self.action, ids=["action:missing"]).reasons)

    def test_updated_and_created_are_not_completion_time(self):
        for field in ("created_at", "updated_at"):
            item = evidence(state="completed", **{field: "2026-09-04T00:00:00Z"})
            self.assertIn("completion_date_not_established", self.check("The Action was completed on Sept 4.", item).reasons)
            self.assertTrue(self.check("The Action is completed.", item).accepted)

    def test_actual_completion_event_date(self):
        item = evidence("action_event", "event", previous_state="waiting_for_other_party",
                        resulting_state="completed", event_type="state_transitioned", timestamp="2026-09-04T12:00:00Z")
        self.assertTrue(self.check("The Action was completed on September 4.", item).accepted)
        self.assertFalse(self.check("The Action was completed on September 5.", item).accepted)

    def test_generic_event_update_not_completion_transition(self):
        item = evidence("action_event", "event", previous_state="completed", resulting_state="completed",
                        timestamp="2026-09-04T12:00:00Z")
        self.assertFalse(self.check("Completed on September 4.", item).accepted)

    def test_incorrect_completion_state(self):
        self.assertFalse(self.check("The Action is completed.", evidence(state="waiting_for_other_party")).accepted)

    def test_reply_requires_outbound(self):
        text = "You replied to Professor Li."
        self.assertFalse(self.check(text, self.action).accepted)
        self.assertFalse(self.check(text, evidence("email", "m", direction="inbound")).accepted)
        self.assertTrue(self.check(text, evidence("email", "m", direction="outbound", excerpt="Professor Li, here is my reply.")).accepted)

    def test_deadline_support(self):
        self.assertTrue(self.check("The deadline is September 10.", evidence(due_at="2026-09-10")).accepted)
        self.assertTrue(self.check("The form is due September 10.", evidence("email", "m", excerpt="Form due September 10.")).accepted)
        self.assertFalse(self.check("The deadline is September 10.", self.action).accepted)

    def test_missing_search_cannot_prove_never(self):
        self.assertFalse(self.check("You never replied.").accepted)
        self.assertFalse(self.check("You never replied.", self.action).accepted)

    def test_gender_not_inferred_and_neutral_allowed(self):
        self.assertFalse(self.check("He confirmed receipt.", self.action).accepted)
        self.assertTrue(self.check("The Action is completed.", self.action).accepted)

    def test_invalid_claim_removed_without_dropping_valid_state(self):
        proposed = ProposedAnswer(claims=[Claim(text="The Action is completed.", evidence_ids=["action:a"]),
            Claim(text="Completed on September 4.", evidence_ids=["action:a"])],
            answer_text="UNSAFE BYPASS: You won a million dollars.", uncertainty="ALSO UNSAFE")
        result = validate_answer(proposed, packet(self.action))
        self.assertIn("The Action is completed.", result.answer)
        self.assertNotIn("September", result.answer)
        self.assertNotIn("UNSAFE", result.answer)

    def test_packet_ignores_reference_only_and_failed_records(self):
        value = build_packet("q", "2026-09-08", [{"ok": True, "result": {"provenance": [{"source_id": "not-loaded"}],
            "action": {"action_id": "a", "goal": "Test", "supporting_evidence": [{"reference_id": "not-loaded"}]} }},
            {"ok": False, "result": {"message_id": "bad", "excerpt": "bad"}}], complete=False)
        self.assertEqual([i.evidence_id for i in value.evidence], ["action:a"])
        self.assertFalse(value.retrieval_complete)

    def test_typed_ids_do_not_collide_and_duplicates_merge(self):
        data = {"ok": True, "result": [{"action_id": "a", "goal": "Test"}, {"message_id": "a", "excerpt": "hi"}]}
        value = build_packet("q", "2026-09-08", [data, data], complete=True)
        self.assertEqual({i.evidence_id for i in value.evidence}, {"action:a", "email:a"})


class FakeReporter:
    def __init__(self, callback):
        self.callback = callback
        self.messages = []
        self.calls = 0

    def with_structured_output(self, schema, **kwargs):
        assert schema is ProposedAnswer
        assert kwargs == {"method": "json_schema", "strict": True, "include_raw": True}
        return self

    def invoke(self, messages):
        self.calls += 1
        self.messages = messages
        value = GroundedEvidencePacket.model_validate_json(messages[-1].content)
        return {"parsed": self.callback(value), "raw": AIMessage(content="structured"), "parsing_error": None}


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "synthetic.sqlite3"
        seed_assistant_fixture(self.path)
        self.retrieval = AssistantRetrievalService(self.path)

    def service(self, responder, reporter=None, turns=6):
        finder = ScriptedChatModel(responder)
        reporter = reporter or FakeReporter(lambda p: ProposedAnswer(claims=[Claim(
            text="The Action is completed.", evidence_ids=["action:act-completed"])], answer_text="draft", uncertainty=None))
        instance = ClaimValidatedAssistantService(self.retrieval, model_factory=lambda: finder,
                    reporter_factory=lambda: reporter, clock=lambda: NOW, max_model_turns=turns)
        return instance, finder, reporter

    def test_single_tool_reporter_isolation_and_read_only(self):
        def respond(turn, messages):
            self.assertTrue(messages[0].content.startswith(SYSTEM_INSTRUCTION))
            return tool_call("get_action", {"action_id": "act-completed"}) if turn == 1 else AIMessage(content="SECRET FINDER DRAFT")
        service, finder, reporter = self.service(respond)
        before = database_snapshot(self.path)
        result = service.query("Which Action completed?")
        self.assertEqual(result["answer"], "The Action is completed.")
        self.assertEqual(finder.calls, 2)
        self.assertEqual(reporter.calls, 1)
        self.assertEqual(len(reporter.messages), 2)
        self.assertNotIn("SECRET FINDER DRAFT", str(reporter.messages))
        self.assertEqual(reporter.messages[0].content, REPORTER_INSTRUCTION)
        self.assertFalse(hasattr(reporter, "bind_tools"))
        self.assertEqual(before, database_snapshot(self.path))
        self.assertTrue(any(s["sourceId"] == "act-completed" for s in result["provenance"]))

    def test_multistep_search_then_timeline(self):
        def respond(turn, messages):
            if turn == 1:
                return tool_call("search_evidence", {"query": "Professor Li"})
            if turn == 2:
                value = json.loads(next(m.content for m in reversed(messages) if isinstance(m, ToolMessage)))
                cid = value["result"]["hits"][0]["conversation_id"]
                return tool_call("get_conversation_timeline", {"conversation_id": cid}, "call-2")
            return AIMessage(content="Finder done")
        reporter = FakeReporter(lambda p: ProposedAnswer(claims=[Claim(text="You replied to Professor Li.",
            evidence_ids=[i.evidence_id for i in p.evidence if i.record.get("direction") == "outbound"])], answer_text="", uncertainty=None))
        service, finder, _ = self.service(respond, reporter)
        self.assertIn("You replied", service.query("Did I reply to Professor Li?")["answer"])
        self.assertEqual(finder.calls, 3)

    def test_unknown_action_error_recovery(self):
        service, finder, reporter = self.service(lambda n, m: tool_call("get_action", {"action_id": "missing"}) if n == 1 else AIMessage(content="No record"),
            FakeReporter(lambda p: ProposedAnswer(claims=[], answer_text="", uncertainty="not found")))
        result = service.query("Unknown Action?")
        self.assertIsNone(result["error"])
        self.assertIn("couldn't establish", result["answer"])
        self.assertEqual(finder.calls, 2)

    def test_bound_does_not_retry_finder(self):
        service, finder, reporter = self.service(lambda n, m: tool_call("get_action", {"action_id": "act-completed"}, f"call-{n}"), turns=3)
        result = service.query("Loop")
        self.assertEqual(finder.calls, 3)
        self.assertEqual(reporter.calls, 1)
        self.assertEqual(result["error"]["code"], "safety_limit")

    def test_commands_do_not_construct_either_model(self):
        fail = Mock(side_effect=AssertionError("No model"))
        service = ClaimValidatedAssistantService(self.retrieval, model_factory=fail, reporter_factory=fail)
        before = database_snapshot(self.path)
        for query in ("/today", "/waiting", "/due", "/completed", "/search professor", "/unknown"):
            self.assertEqual(service.query(query)["mode"], "command")
        fail.assert_not_called()
        self.assertEqual(before, database_snapshot(self.path))

    def test_bad_reporter_output_is_safe(self):
        reporter = FakeReporter(lambda p: {"bad": "private provider details"})
        service, finder, _ = self.service(lambda n, m: AIMessage(content="done"), reporter)
        response = service.query("test")
        self.assertEqual(response["error"]["code"], "agent_unavailable")
        self.assertNotIn("private", str(response))
        self.assertEqual(finder.calls, 1)

    def test_evaluation_observes_reporter_and_packet_offline(self):
        result = run_case(self.path, {"query": "test", "case_id": "offline"}, OfflineModel, runtime="claim-validation")
        self.assertEqual(result["total_turns"], 2)
        self.assertEqual(result["model_calls"][-1]["stage"], "reporter")
        self.assertIn("packet", result["claim_contracts"])
        self.assertTrue(result["database_unchanged"])

    def test_native_responses_structured_output_has_no_tools(self):
        import httpx
        from langchain_openai import ChatOpenAI
        requests = []
        proposal = ProposedAnswer(claims=[Claim(text="The Action is completed.", evidence_ids=["action:act-completed"])],
                                  answer_text="The Action is completed.", uncertainty=None)

        def transport(request):
            body = json.loads(request.content)
            requests.append(body)
            self.assertFalse(body.get("tools"))
            self.assertEqual(body["text"]["format"]["type"], "json_schema")
            self.assertTrue(body["text"]["format"]["strict"])
            self.assertEqual(body["reasoning"]["effort"], "low")
            self.assertEqual(body["max_output_tokens"], 2000)
            self.assertFalse(body["store"])
            return httpx.Response(200, json={"id": "resp_offline", "object": "response", "created_at": 1,
                "model": "configured-gpt", "status": "completed", "output": [{"type": "message", "id": "msg_offline",
                "role": "assistant", "status": "completed", "content": [{"type": "output_text",
                "text": proposal.model_dump_json(), "annotations": []}]}],
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20,
                "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}})

        finder = ScriptedChatModel(lambda n, m: tool_call("get_action", {"action_id": "act-completed"}) if n == 1 else AIMessage(content="done"))
        with httpx.Client(transport=httpx.MockTransport(transport)) as client:
            service = ClaimValidatedAssistantService(self.retrieval, model_factory=lambda: finder,
                reporter_factory=lambda: ChatOpenAI(api_key="synthetic-key", model="configured-gpt", http_client=client,
                    reasoning_effort="low", max_completion_tokens=2000, max_retries=0, use_responses_api=True, store=False))
            result = service.query("Is it completed?")
        self.assertIsNone(result["error"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(result["answer"], "The Action is completed.")


if __name__ == "__main__":
    unittest.main()
