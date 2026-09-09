"""Offline behavior evaluation: real retrieval, fake model, synthetic database."""

from datetime import timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from langchain_core.messages import AIMessage, ToolMessage

from api.personal_action_api import PersonalActionApiApp, make_server
from assistant.langgraph_runtime import SAFETY_BOUND_MESSAGE
from assistant.retrieval import AssistantRetrievalService, InvalidQueryError
from assistant.service import AssistantService, NO_EVIDENCE, SYSTEM_INSTRUCTION, create_assistant_model
from models.action import Action, ActionLifecycleState, ActionProvenance
from models.normalized_email import MessageDirection
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore
from test_assistant_langgraph import NOW, ScriptedChatModel, _seed_database, _event, _email


def seed_assistant_fixture(path):
    conversations = _seed_database(path)
    with SQLiteStore(path) as store:
        message = _email("interview-in", "interview-thread", "Recruiter", "Interview availability",
                         "Please send your interview availability for next week.", NOW,
                         MessageDirection.INBOUND)
        store.upsert_email(message)
        conversation = store.conversation_id_for_email(message)
        repo = ActionRepository(store)
        for action_id, lifecycle, due in (
            ("act-interview", ActionLifecycleState.NEEDS_USER_ACTION, NOW + timedelta(days=2)),
            ("act-completed", ActionLifecycleState.COMPLETED, NOW + timedelta(days=1)),
            ("act-overdue", ActionLifecycleState.NEEDS_USER_ACTION, NOW - timedelta(days=1)),
            ("act-cancelled", ActionLifecycleState.CANCELLED, NOW + timedelta(days=1)),
        ):
            action = Action(action_id, conversation, lifecycle,
                            "Send interview availability" if action_id == "act-interview" else action_id,
                            "Recruiter has availability and confirms a time.", due, NOW, NOW)
            event = _event(action, action_id + "-created")
            from dataclasses import replace
            event = replace(event, provenance=ActionProvenance(
                "Recruiter requested availability; no availability reply is recorded in this evidence.",
                "awaiting_user_availability"))
            repo.create_action_with_event(action, event)
    return conversations


def tool_call(name, args, call_id="call-1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def database_snapshot(path):
    with SQLiteStore(path) as store:
        return list(store.connection.iterdump())


class GroundedAssistantTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "synthetic.sqlite3"
        self.conversations = seed_assistant_fixture(self.db)
        self.retrieval = AssistantRetrievalService(self.db)

    def service(self, responder, turns=6):
        model = ScriptedChatModel(responder)
        return AssistantService(self.retrieval, model_factory=lambda: model,
                                max_model_turns=turns, clock=lambda: NOW), model

    def test_all_commands_bypass_model_and_preserve_state(self):
        factory = Mock(side_effect=AssertionError("Commands must not construct a model"))
        service = AssistantService(self.retrieval, model_factory=factory, clock=lambda: NOW)
        before = database_snapshot(self.db)
        expected = {
            "/today": {"act-interview", "act-overdue"},
            "/waiting": {"act-professor", "act-maintenance"},
            "/completed": {"act-completed"}, "/due": {"act-interview"},
        }
        for query, ids in expected.items():
            with self.subTest(query=query):
                result = service.query(query)
                self.assertEqual(result["mode"], "command")
                self.assertEqual(set(result["metadata"]["action_ids"]), ids)
                self.assertEqual(result["metadata"]["model_turns"], 0)
        search = service.query("/search Professor Li")
        self.assertEqual(search["provenance"][0]["sourceId"], "professor-in")
        self.assertEqual(before, database_snapshot(self.db))
        factory.assert_not_called()

    def test_unknown_and_invalid_commands_are_bounded_and_helpful(self):
        service = AssistantService(self.retrieval, model_factory=Mock(side_effect=AssertionError))
        for query in ("/update", "/unknown", "/search", "/due next year"):
            result = service.query(query)
            self.assertEqual(result["mode"], "command")
            self.assertIn("/search <query>", result["answer"])
            self.assertLess(len(result["answer"]), 200)

    def test_grounding_contract_defines_timestamp_identity_and_absence_rules(self):
        required_rules = (
            "Every user-specific factual claim must be directly supported",
            "updated_at is record update time",
            "neither is automatically a completion, reply",
            "Do not infer gender, identity, relationship, intent, or role",
            "No matching evidence means only that no matching evidence was",
            "State explicit Action states, deadlines, requests, and",
        )
        for rule in required_rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, SYSTEM_INSTRUCTION)

    def test_grounding_contract_allows_explicit_facts_without_vacuous_hedging(self):
        def respond(turn, messages):
            if turn == 1:
                return tool_call("list_actions", {"state": "waiting_for_other_party"})
            actions = json.loads(messages[-1].content)["result"]["actions"]
            self.assertTrue(actions)
            return AIMessage(content="Professor Li is waiting for review.")

        service, _ = self.service(respond)
        result = service.query("What am I waiting on?")
        self.assertEqual(result["answer"], "Professor Li is waiting for review.")
        self.assertTrue(result["provenance"])

    def test_natural_language_enters_graph_and_sources_reach_http(self):
        def respond(turn, messages):
            self.assertEqual(messages[0].type, "system")
            self.assertIn(SYSTEM_INSTRUCTION, messages[0].content)
            if turn == 1:
                return tool_call("list_actions", {"state": "waiting_for_other_party"})
            retrieved = json.loads(messages[-1].content)["result"]["actions"]
            return AIMessage(content="Waiting: " + "; ".join(a["goal"] for a in retrieved))

        model = ScriptedChatModel(respond)
        app = PersonalActionApiApp(self.db, assistant_model_factory=lambda: model)
        before = database_snapshot(self.db)
        server = make_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            connection.request("POST", "/api/assistant/query", json.dumps({"query": "What am I waiting on?"}),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            result = json.loads(response.read())
            connection.close()
            self.assertEqual(response.status, 200)
            self.assertEqual(result["mode"], "agent")
            self.assertEqual(model.calls, 2)
            self.assertIn("Professor Li", result["answer"])
            self.assertEqual({s["actionId"] for s in result["provenance"]}, {"act-professor", "act-maintenance"})
            self.assertEqual(result["metadata"]["tools_called"], ["list_actions"])
            self.assertEqual(before, database_snapshot(self.db))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_multi_step_timeline_reasoning_and_excerpts(self):
        def respond(turn, messages):
            if turn == 1:
                return tool_call("search_evidence", {"query": "Professor Li"})
            if turn == 2:
                hit = json.loads(messages[-1].content)["result"]["hits"][0]
                return tool_call("get_conversation_timeline", {"conversation_id": hit["conversation_id"]}, "timeline")
            timeline = json.loads(messages[-1].content)["result"]["messages"]
            outbound = [m for m in timeline if m["direction"] == "outbound"]
            return AIMessage(content="The retrieved outbound reply says: " + outbound[0]["excerpt"])

        service, model = self.service(respond)
        before = database_snapshot(self.db)
        result = service.query("Did I reply to Professor Li?")
        self.assertEqual(model.calls, 3)
        self.assertIn("Thursday at 2 PM", result["answer"])
        sources = {s["sourceId"]: s for s in result["provenance"]}
        self.assertEqual(sources["professor-out"]["direction"], "outbound")
        self.assertEqual(sources["professor-out"]["conversationId"], self.conversations["professor"])
        self.assertTrue(sources["professor-out"]["timestamp"])
        self.assertIn("Thursday", sources["professor-out"]["excerpt"])
        self.assertNotIn("maintenance-in", sources)
        self.assertEqual(before, database_snapshot(self.db))

    def test_action_detail_then_history_reasoning(self):
        def respond(turn, messages):
            if turn == 1:
                return tool_call("get_action", {"action_id": "act-interview"})
            if turn == 2:
                self.assertEqual(json.loads(messages[-1].content)["result"]["action"]["state"], "needs_user_action")
                return tool_call("get_action_history", {"action_id": "act-interview"}, "history")
            reason = json.loads(messages[-1].content)["result"]["events"][0]["reason"]
            return AIMessage(content=reason)

        service, _ = self.service(respond)
        result = service.query("Why is the interview Action still open?")
        self.assertIn("Recruiter requested availability", result["answer"])
        self.assertIn("action_event", {s["sourceType"] for s in result["provenance"]})

    def test_no_evidence_and_no_tool_cannot_become_confident_negative(self):
        for use_tool in (True, False):
            def respond(turn, _messages):
                if use_tool and turn == 1:
                    return tool_call("search_evidence", {"query": "Absent Person"})
                return AIMessage(content="You never replied. Invented source: secret-email")
            service, _ = self.service(respond)
            result = service.query("Did I reply to Absent Person?")
            self.assertEqual(result["answer"], NO_EVIDENCE)
            self.assertEqual(result["provenance"], [])
            self.assertNotIn("secret-email", json.dumps(result))

    def test_tool_error_recovers_without_negative_claim(self):
        def respond(turn, _messages):
            return (tool_call("get_action", {"action_id": "missing"}) if turn == 1
                    else AIMessage(content="You have no Actions."))
        service, model = self.service(respond)
        result = service.query("Explain missing Action")
        self.assertEqual(model.calls, 2)
        self.assertIn("couldn't retrieve enough evidence", result["answer"])
        self.assertEqual(result["error"]["code"], "incomplete_retrieval")

    def test_loop_and_parallel_call_bounds(self):
        service, model = self.service(lambda turn, _: tool_call("list_actions", {}, str(turn)), turns=3)
        result = service.query("Keep looking")
        self.assertEqual(model.calls, 3)
        self.assertEqual(result["answer"], SAFETY_BOUND_MESSAGE)
        self.assertEqual(result["error"]["code"], "safety_limit")
        flood = AIMessage(content="", tool_calls=[{"name": "list_actions", "args": {}, "id": str(i)} for i in range(5)])
        service, model = self.service(lambda *_: flood)
        result = service.query("Retrieve everything")
        self.assertEqual(model.calls, 1)
        self.assertEqual(result["metadata"]["tools_called"], [])
        self.assertEqual(result["error"]["code"], "safety_limit")

    def test_invalid_tool_schema_is_recoverable(self):
        service, _ = self.service(lambda turn, _: tool_call("get_action", {}) if turn == 1 else AIMessage(content="Could not look it up."))
        result = service.query("Get an Action")
        self.assertEqual(result["error"]["code"], "incomplete_retrieval")
        self.assertNotIn("ValidationError", json.dumps(result))

    def test_api_commands_and_bad_inputs(self):
        app = PersonalActionApiApp(self.db, assistant_model_factory=Mock(side_effect=AssertionError))
        result = app.assistant_query({"query": "/completed"})
        self.assertEqual(result["matches"][0]["id"], "act-completed")
        for query in (None, "", "x" * 2001, 42):
            with self.assertRaises(InvalidQueryError):
                app.assistant_query({"query": query})
        with self.assertRaises(InvalidQueryError):
            app.assistant_query({"query": "question", "previous_queries": ["x"] * 7})

    def test_previous_questions_are_bounded_and_retrieved_again(self):
        def respond(turn, messages):
            self.assertEqual(messages[1].content, "What am I waiting on?")
            if turn == 1:
                return tool_call("get_action", {"action_id": "act-professor"})
            return AIMessage(content="Professor Li is still waiting for confirmation.")
        service, _ = self.service(respond)
        result = service.query("What about Professor Li?", previous_queries=["What am I waiting on?"])
        self.assertTrue(result["provenance"])

    def test_missing_configuration_and_provider_errors_are_safe(self):
        with patch("config.OPENAI_API_KEY", None):
            result = AssistantService(self.retrieval).query("What needs me?")
        self.assertEqual(result["error"]["code"], "not_configured")
        service = AssistantService(self.retrieval, model_factory=Mock(side_effect=RuntimeError("private provider detail")))
        result = service.query("What needs me?")
        self.assertEqual(result["error"]["code"], "agent_unavailable")
        self.assertNotIn("private provider detail", json.dumps(result))

    def test_model_factory_uses_only_assistant_openai_configuration(self):
        with patch("config.OPENAI_API_KEY", "synthetic-key"), patch("config.OPENAI_ASSISTANT_MODEL", "configured-gpt"), patch("assistant.service.ChatOpenAI") as model:
            create_assistant_model()
        args = model.call_args.kwargs
        self.assertEqual(args["model"], "configured-gpt")
        self.assertEqual(args["base_url"], "https://api.openai.com/v1")
        self.assertEqual(args["max_retries"], 0)
        self.assertFalse(args["store"])

    def test_actual_chatopenai_adapter_roundtrip_with_offline_transport(self):
        import httpx
        from langchain_openai import ChatOpenAI
        requests = []

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
            self.assertFalse(body["store"])
            self.assertEqual(body["model"], "configured-gpt")
            self.assertEqual(body["input"][0]["role"], "system")
            if len(requests) == 1:
                output = [{"type": "function_call", "id": "fc_wire", "call_id": "wire-call",
                           "status": "completed", "name": "list_actions",
                           "arguments": json.dumps({"state": "waiting_for_other_party"})}]
            else:
                tool_result = body["input"][-1]
                self.assertEqual(tool_result["type"], "function_call_output")
                self.assertEqual(tool_result["call_id"], "wire-call")
                payload = json.loads(tool_result["output"])
                self.assertTrue(payload["result"]["actions"][0]["provenance"])
                output = [{"type": "message", "id": "msg_offline", "role": "assistant", "status": "completed",
                           "content": [{"type": "output_text", "text": "You are waiting on Professor Li and maintenance.",
                                        "annotations": []}]}]
            return httpx.Response(200, json={"id": "resp_offline", "object": "response",
                "created_at": 1, "model": "configured-gpt", "output": output, "status": "completed",
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20,
                          "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}})

        before = database_snapshot(self.db)
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            with patch("config.OPENAI_API_KEY", "synthetic-key"), patch("config.OPENAI_ASSISTANT_MODEL", "configured-gpt"), patch(
                "assistant.service.ChatOpenAI", side_effect=lambda **kwargs: ChatOpenAI(**kwargs, http_client=client)
            ):
                result = AssistantService(self.retrieval).query("What am I waiting on?")
        self.assertIsNone(result["error"])
        self.assertEqual(len(requests), 2)
        self.assertIn("Professor Li", result["answer"])
        self.assertEqual(before, database_snapshot(self.db))

    def test_ambient_tracing_is_disabled_and_context_is_clipped(self):
        from dataclasses import replace
        from langsmith import get_tracing_context
        original = self.retrieval.get_action("act-professor")
        oversized = replace(original, action=replace(original.action, goal="x" * 1000))

        def respond(turn, messages):
            self.assertFalse(get_tracing_context()["enabled"])
            if turn == 1:
                return tool_call("get_action", {"action_id": "act-professor"})
            action = json.loads(messages[-1].content)["result"]["action"]
            self.assertEqual(len(action["goal"]), 300)
            self.assertEqual(action["provenance"][0]["source_id"], "act-professor")
            return AIMessage(content="x" * 5000)

        service, _ = self.service(respond)
        with patch.object(self.retrieval, "get_action", return_value=oversized), patch.dict(
            "os.environ", {"LANGSMITH_TRACING": "true", "LANGCHAIN_TRACING_V2": "true"}
        ):
            result = service.query("Show the Action")
        self.assertEqual(len(result["answer"]), 4000)
        self.assertEqual(len(result["provenance"][0]["label"]), 300)

    def test_lexical_limit_is_explicit(self):
        service = AssistantService(self.retrieval)
        self.assertTrue(service.query("/search Professor Li")["provenance"])
        self.assertEqual(service.query("/search Did I reply to Professor Li?")["provenance"], [])
        self.assertEqual(service.query("/search Thursday")["provenance"][0]["sourceId"], "professor-in")


if __name__ == "__main__":
    unittest.main()
