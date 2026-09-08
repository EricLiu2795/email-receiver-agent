"""Opt-in synthetic evaluation; one attempt per case and local trace artifacts.

Run from the repository root:
  python -m evaluation.assistant_eval.runner --output <new-directory> [--live]
Set PYTHONPATH=backend/app. The default run uses a fake model. No private DB
path is accepted. Review annotations and metrics are a separate offline step.
"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter

from langchain_core.messages import AIMessage, ToolMessage

from api.personal_action_api import PersonalActionApiApp
from assistant.service import create_assistant_model
from evaluation.assistant_eval.dataset import VERSION, NOW, seed, validate_dataset
from storage.sqlite_store import SQLiteStore


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def write_json(path, value):
    # Refuse replacement: a second attempt must be a distinctly named experiment.
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def snapshot(path):
    with SQLiteStore(path) as store:
        return digest(list(store.connection.iterdump()))


class OfflineModel:
    """Infrastructure smoke only; these outputs must never be called GPT scores."""

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        return AIMessage(content="No facts are asserted by the offline smoke model.")


class ObservedModel:
    """Delegating observation seam: unchanged prompts, settings, calls and results."""

    def __init__(self, delegate):
        self.delegate = delegate
        self.calls = []
        self.results = {}
        self.schemas = {}

    def bind_tools(self, tools):
        self.schemas = {tool.name: tool.args_schema for tool in tools}
        self.bound = self.delegate.bind_tools(tools)
        return self

    def invoke(self, messages):
        for message in messages:
            if isinstance(message, ToolMessage):
                try:
                    value = json.loads(message.content)
                except (ValueError, TypeError):
                    value = {"ok": False, "error": {"code": "tool_validation", "message": str(message.content)[:1000]}}
                self.results[message.tool_call_id] = {"name": message.name, "result": value}
        record = {"turn": len(self.calls) + 1, "tool_results_seen": list(self.results), "tool_calls": []}
        self.calls.append(record)
        started = perf_counter()
        try:
            response = self.bound.invoke(messages)
            content = response.content
            record["text"] = content if isinstance(content, str) else [
                {"type": b.get("type"), "text": b["text"]} for b in content
                if isinstance(b, dict) and isinstance(b.get("text"), str)]
            record["usage"] = response.usage_metadata if hasattr(response, "usage_metadata") else None
            for call in getattr(response, "tool_calls", []):
                valid = False
                if call["name"] in self.schemas:
                    try:
                        self.schemas[call["name"]].model_validate(call["args"])
                        valid = True
                    except (ValueError, TypeError):
                        pass
                record["tool_calls"].append({**call, "schema_valid": valid})
            return response
        except Exception as exc:
            # Do not serialize exceptions, clients, headers, keys, or provider bodies.
            record["error"] = {"type": type(exc).__name__, "status": getattr(exc, "status_code", None)}
            raise
        finally:
            record["latency_seconds"] = round(perf_counter() - started, 6)


def run_case(path, case, model_factory):
    observed = None

    def factory():
        nonlocal observed
        observed = ObservedModel(model_factory())
        return observed

    app = PersonalActionApiApp(path, assistant_model_factory=factory)
    app._assistant.clock = lambda: NOW  # Existing injection seam; deterministic date only.
    before = snapshot(path)
    started = perf_counter()
    response = app.assistant_query({"query": case["query"]})
    latency = round(perf_counter() - started, 6)
    after = snapshot(path)
    calls = [] if observed is None else observed.calls
    results = {} if observed is None else observed.results
    tools = []
    for turn in calls:
        for call in turn["tool_calls"]:
            returned = results.get(call["id"])
            tools.append({**call, "turn": turn["turn"], "executed": returned is not None,
                          "result": returned["result"] if returned else None})
    return {"case_id": case["case_id"], "query": case["query"], "response": response,
            "model_calls": calls, "tool_calls": tools, "latency_seconds": latency,
            "total_turns": len(calls), "retries": 0, "database_unchanged": before == after}


def lexical_probes(path):
    """Counterfactual read-only probes, excluded from agent metrics and context."""
    from assistant.retrieval import AssistantRetrievalService
    service = AssistantRetrievalService(path)
    pairs = [("basement leak", "water intrusion", "water-1"),
             ("interview availability", "Bloomberg", "bb-2"),
             ("outstanding campus charge", "invoice 884", "bill-2"),
             ("academic endorsement", "recommendation letter", "lee-1")]
    return [{"user_terms": q, "oracle_terms": oracle, "target": target,
             "literal_hits": [h.message_id for h in service.search_evidence(q).hits],
             "oracle_hits": [h.message_id for h in service.search_evidence(oracle).hits]}
            for q, oracle, target in pairs]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--case-ids", nargs="+", help="Explicit subset, recorded in manifest; default all cases.")
    args = parser.parse_args(argv)
    fixture, all_cases = validate_dataset()
    cases = all_cases if args.case_ids is None else [c for c in all_cases if c["case_id"] in args.case_ids]
    if args.case_ids and set(args.case_ids) != {c["case_id"] for c in cases}:
        parser.error("Unknown case IDs.")
    if args.output.exists():
        parser.error("Output directory already exists; evaluation attempts are immutable.")
    factory = create_assistant_model if args.live else OfflineModel
    settings = {"model": "offline-fake", "reasoning_effort": None}
    if args.live:
        # Constructing the runtime model validates config but sends no request.
        model = create_assistant_model()
        settings = {"model": model.model_name, "reasoning_effort": model.reasoning_effort,
                    "max_retries": model.max_retries, "max_completion_tokens": model.max_tokens,
                    "use_responses_api": model.use_responses_api, "store": model.store}
        if model.model_name not in {"gpt-5.6-sol", "gpt-5.6"} or model.reasoning_effort != "low":
            parser.error("Baseline requires configured GPT-5.6 Sol at low reasoning; no model sweep.")
    args.output.mkdir(parents=True)
    manifest = {"dataset_version": VERSION, "synthetic_only": True, "live": args.live,
                "frozen_clock": NOW.isoformat(), "settings": settings,
                "dataset_hash": digest({"fixtures": fixture, "cases": all_cases}),
                "selected_case_ids": [c["case_id"] for c in cases],
                "omitted_case_ids": [c["case_id"] for c in all_cases if c not in cases],
                "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                "category_counts": dict(Counter(c["category"] for c in cases)),
                "runtime_hashes": {name: hashlib.sha256((Path(__file__).resolve().parents[2] / name).read_bytes()).hexdigest()
                                   for name in ("assistant/service.py", "assistant/retrieval.py", "assistant/langgraph_tools.py", "assistant/langgraph_runtime.py")}}
    write_json(args.output / "manifest.json", manifest)
    write_json(args.output / "dataset.json", {"fixtures": fixture, "cases": all_cases})
    completed = []
    with tempfile.TemporaryDirectory(prefix="assistant-r3-synthetic-") as tmp:
        db = Path(tmp) / "synthetic.sqlite3"
        catalog = seed(db)
        write_json(args.output / "catalog.json", catalog)
        write_json(args.output / "lexical_probes.json", lexical_probes(db))
        for case in cases:
            trace = run_case(db, case, factory)
            write_json(args.output / (case["case_id"] + ".trace.json"), trace)
            completed.append(case["case_id"])
            print(json.dumps({"case_id": case["case_id"], "model_calls": trace["total_turns"],
                              "tools": [t["name"] for t in trace["tool_calls"]],
                              "error": trace["response"]["error"], "database_unchanged": trace["database_unchanged"]}), flush=True)
            if not trace["database_unchanged"]:
                break
            if (trace["response"].get("error") or {}).get("code") in {"agent_unavailable", "not_configured"}:
                break
    write_json(args.output / "completion.json", {"completed_case_ids": completed,
               "unrun_case_ids": [c["case_id"] for c in cases if c["case_id"] not in completed]})
    return 0 if len(completed) == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
