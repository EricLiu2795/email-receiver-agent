"""Thin local HTTP API for the Personal Action Agent demo.

Stdlib-only (no web framework added).  Reads flow through ActionRepository;
mutations flow through PersonalActionService — the accepted human-correction
application boundary (origin=USER, append-only ActionEvent).  The frontend
never touches the database directly.

Endpoints:
    GET  /api/actions                     active Actions
    GET  /api/actions?include_completed=1 all Actions
    GET  /api/actions/{id}                one Action (detail + evidence)
    POST /api/actions/{id}/complete       mark Done (user override)
    POST /api/actions/{id}/cancel         cancel (user override)
    POST /api/assistant/query             slash commands or grounded GPT answers
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re

from api.action_view import ActionViewMapper
from assistant.service import AssistantService, create_assistant_model
from assistant.retrieval import (
    AssistantRetrievalError,
    AssistantRetrievalService,
    InvalidDateRangeError,
    InvalidLifecycleStateError,
    InvalidQueryError,
    InvalidRetrievalLimitError,
    MAX_HISTORY_EVENTS,
    ProvenanceReference,
    RetrievedMessage,
    UnknownActionError,
    UnknownConversationError,
)
from models.action import ActionEvent, EvidenceReference
from personal_agent.action_service import PersonalActionService
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "personal_action_demo.sqlite3"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
EXCERPT_CHARS = 300


class PersonalActionApiApp:
    """Testable API application: reads via repository, mutations via the service."""

    def __init__(self, db_path: str | Path, *, assistant_model_factory=create_assistant_model,
                 assistant_runtime="baseline", assistant_reporter_factory=None, assistant_observer=None):
        self.db_path = Path(db_path)
        self._service = PersonalActionService(self.db_path)
        self._retrieval = AssistantRetrievalService(self.db_path)
        if assistant_runtime == "claim-validation":
            from assistant.claim_service import ClaimValidatedAssistantService
            self._assistant = ClaimValidatedAssistantService(
                self._retrieval, model_factory=assistant_model_factory,
                reporter_factory=assistant_reporter_factory, observer=assistant_observer)
        elif assistant_runtime == "baseline":
            self._assistant = AssistantService(self._retrieval, model_factory=assistant_model_factory)
        else:
            raise ValueError("Unknown Assistant runtime.")
        self._mapper = ActionViewMapper(self._message_meta)

    # -- evidence enrichment (backend-internal; never exposes a raw full body) --
    def _message_meta(self, reference_id: str) -> dict | None:
        with SQLiteStore(self.db_path) as store:
            row = store.connection.execute(
                """
                SELECT provider, from_name, from_email, subject, received_at, direction, body
                FROM emails WHERE id = ?
                """,
                (reference_id,),
            ).fetchone()
        if row is None:
            return None
        body = row["body"] or ""
        direction = row["direction"] or ""
        return {
            "provider": row["provider"],
            "sender_label": (row["from_name"] or row["from_email"] or "").strip() or None,
            "subject": row["subject"],
            "received_at": row["received_at"],
            "direction": direction if direction and direction != "unknown" else "inbound",
            "excerpt": body[:EXCERPT_CHARS],
        }

    def _view(self, action, event_limit: int | None = None) -> dict:
        with SQLiteStore(self.db_path) as store:
            events = tuple(ActionRepository(store).list_action_events(action.action_id, limit=event_limit))
        return self._mapper.map(action, events)

    # -- reads --
    def list_actions(self, include_completed: bool = False) -> dict:
        with SQLiteStore(self.db_path) as store:
            repository = ActionRepository(store)
            actions = (
                repository.list_all_actions()
                if include_completed else repository.list_active_actions()
            )
        return {"actions": [self._view(action) for action in actions]}

    def action_detail(self, action_id: str) -> dict | None:
        with SQLiteStore(self.db_path) as store:
            action = ActionRepository(store).get_action(action_id)
        if action is None:
            return None
        return self._view(action)

    # -- Assistant retrieval seam -------------------------------------------
    @staticmethod
    def _iso(value: date | datetime | None) -> str | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return value.isoformat()

    @classmethod
    def _date_bound(cls, value, field: str) -> date | datetime | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise InvalidDateRangeError(f"{field} must be an ISO date or datetime.")
        text = value.strip()
        try:
            if len(text) == 10:
                return date.fromisoformat(text)
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise InvalidDateRangeError(f"{field} must be an ISO date or datetime.") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise InvalidDateRangeError(f"{field} datetime must be timezone-aware.")
        return parsed

    @classmethod
    def _provenance(cls, reference: ProvenanceReference) -> dict:
        return {
            "sourceType": reference.source_type.value,
            "sourceId": reference.source_id,
            "timestamp": cls._iso(reference.timestamp),
            "actionId": reference.action_id,
            "conversationId": reference.conversation_id,
            "actionEventId": reference.action_event_id,
        }

    @classmethod
    def _evidence_reference(cls, reference: EvidenceReference) -> dict:
        return {
            "sourceType": "email" if reference.kind.value == "message" else reference.kind.value,
            "sourceId": reference.reference_id,
            "conversationId": reference.conversation_id,
        }

    @classmethod
    def _event(cls, event: ActionEvent, provenance: ProvenanceReference) -> dict:
        payload = {
            "eventId": event.event_id,
            "actionId": event.action_id,
            "conversationId": event.conversation_id,
            "timestamp": cls._iso(event.occurred_at),
            "eventType": event.event_type.value,
            "actor": event.origin.value,
            "source": event.origin.value,
            "reason": event.provenance.reason,
            "reasonCode": event.provenance.reason_code,
            "supportingEvidence": [cls._evidence_reference(item) for item in event.supporting_evidence],
            "provenance": cls._provenance(provenance),
        }
        if event.previous_state is not None:
            payload["previousState"] = event.previous_state.value
        if event.resulting_state is not None:
            payload["resultingState"] = event.resulting_state.value
        if event.due_date_update is not None:
            payload["dueDateUpdate"] = {
                "operation": event.due_date_update.operation.value,
                "value": cls._iso(event.due_date_update.due_at),
            }
        return payload

    @classmethod
    def _message(cls, message: RetrievedMessage) -> dict:
        payload = {
            "messageId": message.message_id,
            "conversationId": message.conversation_id,
            "timestamp": cls._iso(message.timestamp),
            "direction": message.direction.value,
            "sender": {"name": message.sender_name, "email": message.sender_email},
            "recipients": list(message.recipients),
            "subject": message.subject,
            "excerpt": message.excerpt,
            "provenance": cls._provenance(message.provenance),
        }
        if hasattr(message, "matched_fields"):
            payload["matchedFields"] = list(message.matched_fields)
        return payload

    def assistant_query(self, payload: dict) -> dict:
        """Dispatch commands/text; retain explicit operations for existing clients."""
        if not isinstance(payload, dict):
            raise AssistantRetrievalError("Assistant query must be a JSON object.")
        if "operation" not in payload:
            result = self._assistant.query(payload.get("query"), previous_queries=payload.get("previous_queries"))
            result["matches"] = [
                self._view(self._retrieval.get_action(action_id).action, MAX_HISTORY_EVENTS)
                for action_id in result["metadata"].get("action_ids", [])
            ]
            return result
        operation = payload.get("operation")
        if not isinstance(operation, str):
            raise AssistantRetrievalError("Assistant operation is required.")

        if operation == "list_actions":
            result = self._retrieval.list_actions(
                state=payload.get("state"),
                due_before=self._date_bound(payload.get("due_before"), "due_before"),
                due_after=self._date_bound(payload.get("due_after"), "due_after"),
                limit=payload.get("limit"),
            )
            actions = [self._view(item.action, MAX_HISTORY_EVENTS) for item in result]
            return {
                "operation": operation,
                "actions": actions,
                "matches": actions,
                "provenance": [self._provenance(ref) for item in result for ref in item.provenance],
            }

        if operation == "get_action":
            result = self._retrieval.get_action(payload.get("action_id"))
            action = self._view(result.action, MAX_HISTORY_EVENTS)
            return {
                "operation": operation,
                "action": action,
                "matches": [action],
                "provenance": [self._provenance(ref) for ref in result.provenance],
            }

        if operation == "get_action_history":
            result = self._retrieval.get_action_history(payload.get("action_id"))
            return {
                "operation": operation,
                "actionId": result.action.action.action_id,
                "history": [
                    self._event(event, provenance)
                    for event, provenance in zip(result.events, result.provenance)
                ],
                "provenance": [self._provenance(ref) for ref in result.provenance],
            }

        if operation == "get_conversation_timeline":
            result = self._retrieval.get_conversation_timeline(
                payload.get("conversation_id"),
                limit=payload.get("limit"),
            )
            return {
                "operation": operation,
                "conversationId": result.conversation_id,
                "timeline": [self._message(item) for item in result.messages],
                "provenance": [self._provenance(ref) for ref in result.provenance],
            }

        if operation == "search_evidence":
            result = self._retrieval.search_evidence(payload.get("query"), limit=payload.get("limit"))
            evidence = [self._message(item) for item in result.hits]
            matched_ids = {item.message_id for item in result.hits}
            matched_conversations = {item.conversation_id for item in result.hits}
            action_results = self._retrieval.list_actions(limit=50)
            matches = [
                self._view(item.action, MAX_HISTORY_EVENTS)
                for item in action_results
                if item.action.conversation_id in matched_conversations
                or any(reference.reference_id in matched_ids for reference in item.action.supporting_evidence)
            ]
            return {
                "operation": operation,
                "query": result.query,
                "evidence": evidence,
                "matches": matches,
                "summary": f"Found {len(evidence)} matching communication records.",
                "provenance": [self._provenance(ref) for ref in result.provenance],
            }

        raise AssistantRetrievalError(f"Unsupported Assistant operation: {operation}.")

    # -- mutations (through the accepted human-correction boundary) --
    def complete(self, action_id: str) -> dict:
        return self._mutation_result(self._service.complete_action(action_id))

    def cancel(self, action_id: str) -> dict:
        return self._mutation_result(self._service.cancel_action(action_id))

    @staticmethod
    def _mutation_result(result) -> dict:
        return {
            "ok": result.status.value in ("completed", "cancelled", "no_change"),
            "status": result.status.value,
            "action_id": result.action_id,
            "error_category": result.error_category,
        }


class _ActionApiHandler(BaseHTTPRequestHandler):
    app: PersonalActionApiApp = None  # injected by make_server

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, code: int, message: str) -> None:
        self._send(code, {"error": message})

    def do_OPTIONS(self):
        self._send(200, {})

    def do_GET(self):
        path, query = (self.path.split("?", 1) + [""])[:2]
        params = {}
        for item in query.split("&"):
            if "=" in item:
                key, _, value = item.partition("=")
                params[key] = value
        if path == "/api/actions":
            include = params.get("include_completed", "").lower() in ("1", "true", "yes")
            try:
                self._send(200, self.app.list_actions(include_completed=include))
            except Exception:
                self._send_error(500, "Unable to read Actions.")
            return
        match = re.fullmatch(r"/api/actions/([^/]+)", path)
        if match:
            detail = self.app.action_detail(match.group(1))
            if detail is None:
                self._send_error(404, "Action not found.")
            else:
                self._send(200, {"action": detail})
            return
        self._send_error(404, "Not found.")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/assistant/query":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                if content_length < 0 or content_length > 64 * 1024:
                    raise AssistantRetrievalError("Assistant query body is too large.")
                raw = self.rfile.read(content_length)
                payload = json.loads(raw.decode("utf-8")) if raw else None
                response = self.app.assistant_query(payload)
            except (UnknownActionError, UnknownConversationError) as exc:
                self._send_error(404, str(exc))
                return
            except (
                InvalidDateRangeError,
                InvalidLifecycleStateError,
                InvalidQueryError,
                InvalidRetrievalLimitError,
                AssistantRetrievalError,
                json.JSONDecodeError,
                UnicodeDecodeError,
                ValueError,
            ) as exc:
                self._send_error(400, str(exc))
                return
            except Exception:
                self._send_error(500, "Unable to retrieve Assistant context.")
                return
            self._send(200, response)
            return
        match = re.fullmatch(r"/api/actions/([^/]+)/(complete|cancel)", path)
        if match is None:
            self._send_error(404, "Not found.")
            return
        action_id, command = match.group(1), match.group(2)
        try:
            payload = self.app.complete(action_id) if command == "complete" else self.app.cancel(action_id)
        except Exception:
            self._send_error(500, "Unable to apply command.")
            return
        code = {
            "completed": 200, "cancelled": 200, "no_change": 200,
            "not_found": 404, "rejected": 409, "persistence_failed": 500,
        }.get(payload.get("status"), 500)
        if code >= 400:
            self._send_error(code, payload.get("error_category") or "Command failed.")
        else:
            self._send(code, payload)

    def log_message(self, fmt, *args):
        pass  # quiet local server


def make_server(app: PersonalActionApiApp, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT):
    handler = type("ActionApiHandler", (_ActionApiHandler,), {"app": app})
    return ThreadingHTTPServer((host, port), handler)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Local Personal Action Agent API.")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH))
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--assistant-runtime", choices=("baseline", "claim-validation"), default="baseline")
    args = parser.parse_args(argv)
    app = PersonalActionApiApp(args.db, assistant_runtime=args.assistant_runtime)
    server = make_server(app, args.host, args.port)
    print(f"Personal Action API serving on http://{args.host}:{args.port} (db={args.db})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
