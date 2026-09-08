"""Offline compatibility spike tests for the LangGraph Assistant runtime."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from assistant.langgraph_runtime import (  # noqa: E402
    SAFETY_BOUND_MESSAGE,
    AssistantLangGraphRuntime,
)
from assistant.langgraph_tools import AssistantReadOnlyToolset  # noqa: E402
from models.action import (  # noqa: E402
    Action,
    ActionEvent,
    ActionEventType,
    ActionLifecycleState,
    ActionOrigin,
    ActionProvenance,
    EvidenceReference,
    EvidenceReferenceKind,
)
from models.normalized_email import MessageDirection, NormalizedEmail  # noqa: E402
from storage.action_repository import ActionRepository  # noqa: E402
from storage.sqlite_store import SQLiteStore  # noqa: E402


UTC = timezone.utc
NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)


def _email(message_id, thread, sender, subject, body, received_at, direction):
    return NormalizedEmail(
        id=message_id,
        account="langgraph-test",
        provider="test-mail",
        from_name=sender,
        from_email=sender.lower().replace(" ", ".") + "@example.test",
        to=["user@example.test"] if direction is MessageDirection.INBOUND else ["professor@example.test"],
        subject=subject,
        received_at=received_at,
        body=body,
        has_attachments=False,
        direction=direction,
        provider_conversation_id=thread,
        thread_id=thread,
    )


def _event(action, event_id):
    return ActionEvent(
        event_id=event_id,
        action_id=action.action_id,
        conversation_id=action.conversation_id,
        event_type=ActionEventType.CREATED,
        occurred_at=action.created_at,
        origin=ActionOrigin.SYSTEM_OR_MIGRATION,
        provenance=ActionProvenance("LangGraph test fixture", "test_fixture"),
        resulting_state=action.lifecycle_state,
        supporting_evidence=action.supporting_evidence,
    )


def _seed_database(path: Path) -> dict[str, str]:
    with SQLiteStore(path) as store:
        messages = [
            _email(
                "professor-in",
                "professor-thread",
                "Professor Li",
                "Research meeting availability",
                "Please confirm whether Thursday works.",
                NOW - timedelta(days=2),
                MessageDirection.INBOUND,
            ),
            _email(
                "professor-out",
                "professor-thread",
                "User",
                "Re: Research meeting availability",
                "Thursday at 2 PM works for me.",
                NOW - timedelta(days=1),
                MessageDirection.OUTBOUND,
            ),
            _email(
                "maintenance-in",
                "maintenance-thread",
                "Maintenance",
                "Repair update",
                "The repair is queued.",
                NOW - timedelta(hours=12),
                MessageDirection.INBOUND,
            ),
        ]
        for message in messages:
            store.upsert_email(message)
        conversations = {
            message.id: store.conversation_id_for_email(message)
            for message in messages
        }
        repo = ActionRepository(store)
        actions = [
            Action(
                action_id="act-professor",
                conversation_id=conversations["professor-in"],
                lifecycle_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                goal="Wait for Professor Li to confirm",
                resolution_description="Professor Li confirms the meeting.",
                created_at=NOW - timedelta(days=2),
                updated_at=NOW - timedelta(days=1),
                supporting_evidence=(
                    EvidenceReference("professor-in", EvidenceReferenceKind.MESSAGE, conversations["professor-in"]),
                    EvidenceReference("professor-out", EvidenceReferenceKind.MESSAGE, conversations["professor-in"]),
                ),
            ),
            Action(
                action_id="act-maintenance",
                conversation_id=conversations["maintenance-in"],
                lifecycle_state=ActionLifecycleState.WAITING_FOR_OTHER_PARTY,
                goal="Wait for maintenance repair",
                resolution_description="Maintenance completes the repair.",
                created_at=NOW - timedelta(days=1),
                updated_at=NOW - timedelta(days=1),
                supporting_evidence=(
                    EvidenceReference("maintenance-in", EvidenceReferenceKind.MESSAGE, conversations["maintenance-in"]),
                ),
            ),
        ]
        for action in actions:
            repo.create_action_with_event(action, _event(action, action.action_id + "-created"))
    return {"professor": conversations["professor-in"], "maintenance": conversations["maintenance-in"]}


@dataclass
class ScriptedChatModel:
    responder: object

    def __post_init__(self):
        self.calls = 0
        self.bound_tools = []

    def bind_tools(self, tools):
        self.bound_tools = list(tools)
        return self

    def invoke(self, messages):
        self.calls += 1
        return self.responder(self.calls, list(messages))


class AssistantLangGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "assistant.sqlite3"
        self.conversations = _seed_database(self.db)
        self.toolset = AssistantReadOnlyToolset.from_db_path(self.db)
        self.tools = self.toolset.tools()
        self.by_name = {item.name: item for item in self.tools}

    def tearDown(self):
        self.temp.cleanup()

    def test_tool_schemas_are_typed_and_read_only(self):
        self.assertEqual(
            set(self.by_name),
            {
                "list_actions",
                "get_action",
                "get_action_history",
                "search_evidence",
                "get_conversation_timeline",
            },
        )
        list_schema = self.by_name["list_actions"].args_schema.model_json_schema()
        self.assertEqual(
            set(list_schema["properties"]),
            {"state", "due_before", "due_after", "limit"},
        )
        search_schema = self.by_name["search_evidence"].args_schema.model_json_schema()
        self.assertEqual(set(search_schema["properties"]), {"query", "limit"})

        with SQLiteStore(self.db) as store:
            before = store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0]
        self.assertEqual(json.loads(self.by_name["list_actions"].invoke({"state": "waiting_for_other_party"}))["ok"], True)
        self.assertEqual(json.loads(self.by_name["get_action"].invoke({"action_id": "act-professor"}))["ok"], True)
        self.assertEqual(json.loads(self.by_name["get_action_history"].invoke({"action_id": "act-professor"}))["ok"], True)
        self.assertEqual(json.loads(self.by_name["search_evidence"].invoke({"query": "Professor Li"}))["ok"], True)
        self.assertEqual(
            json.loads(
                self.by_name["get_conversation_timeline"].invoke(
                    {"conversation_id": self.conversations["professor"]}
                )
            )["ok"],
            True,
        )
        with SQLiteStore(self.db) as store:
            after = store.connection.execute("SELECT COUNT(*) FROM action_events").fetchone()[0]
        self.assertEqual(before, after)

    def test_tool_results_are_bounded_provenance_aware_and_validate_arguments(self):
        search = json.loads(self.by_name["search_evidence"].invoke({"query": "Professor Li", "limit": 1}))
        self.assertTrue(search["ok"])
        self.assertEqual(search["result"]["hits"][0]["provenance"]["source_type"], "email")
        self.assertLessEqual(len(search["result"]["hits"]), 1)

        invalid = json.loads(self.by_name["search_evidence"].invoke({"query": "x", "limit": 51}))
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error"]["code"], "invalid_limit")

        unknown = json.loads(self.by_name["get_action"].invoke({"action_id": "missing"}))
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"]["code"], "unknown_action")

    def test_single_tool_loop_waiting_question(self):
        def respond(calls, _messages):
            if calls == 1:
                from langchain_core.messages import AIMessage

                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "list_actions",
                            "args": {"state": "waiting_for_other_party"},
                            "id": "call-waiting",
                        }
                    ],
                )
            from langchain_core.messages import AIMessage

            return AIMessage(content="You are waiting on Professor Li and maintenance.")

        model = ScriptedChatModel(respond)
        runtime = AssistantLangGraphRuntime.create(model, self.tools, max_model_turns=4)
        result = runtime.invoke("What am I waiting on?")
        self.assertEqual(model.calls, 2)
        self.assertIn("Professor Li", result["messages"][-1].content)
        tool_messages = [message for message in result["messages"] if message.type == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn("source_type", tool_messages[0].content)

    def test_multi_tool_loop_preserves_provenance_between_steps(self):
        def respond(calls, messages):
            from langchain_core.messages import AIMessage

            if calls == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "search_evidence",
                            "args": {"query": "Professor Li"},
                            "id": "call-search",
                        }
                    ],
                )
            if calls == 2:
                search_payload = json.loads(messages[-1].content)
                conversation_id = search_payload["result"]["hits"][0]["conversation_id"]
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "get_conversation_timeline",
                            "args": {"conversation_id": conversation_id},
                            "id": "call-timeline",
                        }
                    ],
                )
            return AIMessage(content="Yes, you already replied to Professor Li.")

        model = ScriptedChatModel(respond)
        runtime = AssistantLangGraphRuntime.create(model, self.tools, max_model_turns=5)
        result = runtime.invoke("Did I already reply to Professor Li?")
        self.assertEqual(model.calls, 3)
        self.assertIn("already replied", result["messages"][-1].content)
        tool_messages = [message for message in result["messages"] if message.type == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertIn("source_type", tool_messages[0].content)
        self.assertIn("source_type", tool_messages[1].content)

    def test_unknown_action_tool_error_recovers_as_final_response(self):
        def respond(calls, _messages):
            from langchain_core.messages import AIMessage

            if calls == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "get_action",
                            "args": {"action_id": "missing"},
                            "id": "call-missing",
                        }
                    ],
                )
            return AIMessage(content="I could not find that Action.")

        result = AssistantLangGraphRuntime.create(
            ScriptedChatModel(respond), self.tools, max_model_turns=4
        ).invoke("Show missing Action")
        self.assertIn("could not find", result["messages"][-1].content)
        self.assertIn("unknown_action", result["messages"][-2].content)

    def test_repeated_tool_calls_hit_safety_bound(self):
        def repeat(_calls, _messages):
            from langchain_core.messages import AIMessage

            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "list_actions",
                        "args": {"state": "waiting_for_other_party"},
                        "id": f"call-repeat-{_calls}",
                    }
                ],
            )

        model = ScriptedChatModel(repeat)
        result = AssistantLangGraphRuntime.create(model, self.tools, max_model_turns=3).invoke("loop")
        self.assertEqual(model.calls, 3)
        self.assertEqual(result["messages"][-1].content, SAFETY_BOUND_MESSAGE)


if __name__ == "__main__":
    unittest.main()
