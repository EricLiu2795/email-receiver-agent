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
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re

from api.action_view import ActionViewMapper
from personal_agent.action_service import PersonalActionService
from storage.action_repository import ActionRepository
from storage.sqlite_store import SQLiteStore


DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "personal_action_demo.sqlite3"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
EXCERPT_CHARS = 300


class PersonalActionApiApp:
    """Testable API application: reads via repository, mutations via the service."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self._service = PersonalActionService(self.db_path)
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

    def _view(self, action) -> dict:
        with SQLiteStore(self.db_path) as store:
            events = tuple(ActionRepository(store).list_action_events(action.action_id))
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
    args = parser.parse_args(argv)
    app = PersonalActionApiApp(args.db)
    server = make_server(app, args.host, args.port)
    print(f"Personal Action API serving on http://{args.host}:{args.port} (db={args.db})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
