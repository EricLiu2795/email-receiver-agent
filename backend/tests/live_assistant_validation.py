"""Opt-in OpenAI validation using a temporary, exclusively synthetic database.

Never discovered by unittest. Run with --live to authorize up to three questions
and six model calls per question. No inbox path is accepted. No retries, traces,
credentials, provider response bodies, or persistent mail data are recorded.
"""

import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from assistant.retrieval import AssistantRetrievalService
from assistant.service import AssistantService, create_assistant_model
from test_tool_grounded_assistant import seed_assistant_fixture, database_snapshot


class CountedModel:
    """Count attempts without capturing messages or exposing provider details."""

    def __init__(self):
        self.model = create_assistant_model()
        self.calls = 0
        self.failure = None

    def bind_tools(self, tools):
        self.bound = self.model.bind_tools(tools)
        return self

    def invoke(self, messages):
        self.calls += 1
        try:
            return self.bound.invoke(messages)
        except Exception as exc:
            # Types/statuses aid compatibility diagnosis without logging the
            # provider body, headers, key, organization, or request messages.
            self.failure = {"type": type(exc).__name__, "status": getattr(exc, "status_code", None)}
            if self.failure["status"] == 400:
                # Only schema/model errors on this synthetic-only request are
                # useful here. Redact the configured key defensively; never
                # emit response bodies or headers.
                import config
                detail = str(exc)
                if config.OPENAI_API_KEY:
                    detail = detail.replace(config.OPENAI_API_KEY, "[redacted]")
                self.failure["request_error"] = detail[:800]
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--scenario", choices=("waiting", "reply", "history", "all"), default="all")
    args = parser.parse_args()
    if not args.live:
        parser.error("Explicit --live is required. Only synthetic data will be used.")
    scenarios = {
        "waiting": "What am I waiting on?",
        "reply": "Did I already reply to Professor Li about the research meeting?",
        "history": "Why is the interview Action still open?",
    }
    all_passed = True
    with tempfile.TemporaryDirectory(prefix="assistant-synthetic-live-") as directory:
        path = Path(directory) / "synthetic.sqlite3"
        seed_assistant_fixture(path)
        before = database_snapshot(path)
        for name, question in scenarios.items():
            if args.scenario not in (name, "all"):
                continue
            model = CountedModel()
            service = AssistantService(AssistantRetrievalService(path), model_factory=lambda: model)
            result = service.query(question)
            sources = result["provenance"]
            source_ids = {s["sourceId"] for s in sources}
            answer = result["answer"].lower()
            grounded = {
                "waiting": {"act-professor", "act-maintenance"} <= source_ids and "maintenance" in answer,
                "reply": "professor-out" in source_ids and "thursday" in answer,
                "history": any(s["sourceType"] == "action_event" and s["actionId"] == "act-interview" for s in sources)
                           and "availability" in answer,
            }[name]
            unchanged = before == database_snapshot(path)
            passed = result["error"] is None and grounded and unchanged
            all_passed = all_passed and passed
            print(json.dumps({"scenario": name, "passed": passed, "model_calls": model.calls,
                              "tools_called": result["metadata"].get("tools_called", []),
                              "source_ids": sorted(source_ids), "answer": result["answer"],
                              "error": result["error"], "provider_failure": model.failure,
                              "database_unchanged": unchanged}), flush=True)
            # A configuration/provider failure stops the run; no retry or other
            # questions are attempted merely to obtain preferred prose.
            if result["error"] and result["error"]["code"] in {"agent_unavailable", "not_configured"}:
                break
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
