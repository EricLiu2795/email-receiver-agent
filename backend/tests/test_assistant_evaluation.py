"""Offline tests for the evaluation harness, not an agent quality benchmark."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from langchain_core.messages import AIMessage
from evaluation.assistant_eval.dataset import cases, seed, validate_dataset
from evaluation.assistant_eval.runner import run_case, digest, OfflineModel, lexical_probes, write_json
from evaluation.assistant_eval.metrics import mechanical, context_records, validate_review, summarize
from evaluation.assistant_eval.review import bind, fingerprint
from assistant.retrieval import AssistantRetrievalService
from assistant.langgraph_tools import AssistantReadOnlyToolset


class Fake:
    def __init__(self, steps):
        self.steps = iter(steps)
    def bind_tools(self, tools):
        return self
    def invoke(self, messages):
        return next(self.steps)


def call(name, args, cid="call-1"):
    return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=cid)])


class AssistantEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.sqlite3"
        self.catalog = seed(self.path)
        self.cases = {c["case_id"]: c for c in cases()}

    def test_dataset_covers_requested_categories_and_all_gold_is_synthetic(self):
        fixture, gold = validate_dataset()
        self.assertEqual(len(gold), 41)
        self.assertEqual(len({c["category"] for c in gold}), 10)
        self.assertEqual(sum(c["expected_mode"] == "command" for c in gold), 7)
        self.assertEqual({m["conversation"] for m in fixture["messages"]}, set(self.catalog["conversations"]))
        self.assertTrue(all(c["expected_answer_facts"] for c in gold if c["expected_mode"] == "agent"))

    def test_seed_refuses_existing_database(self):
        with self.assertRaises(ValueError):
            seed(self.path)

    def test_commands_are_exact_ordered_bounded_and_never_construct_model(self):
        def forbidden():
            raise AssertionError("Command invoked a model")
        for case in self.cases.values():
            if case["expected_mode"] == "command":
                trace = run_case(self.path, case, forbidden)
                score = mechanical(case, trace, self.catalog)
                self.assertTrue(score["command_pass"], (case["case_id"], score))

    def test_trace_records_multistep_arguments_results_and_provenance(self):
        case = self.cases["history-li"]
        fake = Fake([call("search_evidence", {"query": "Professor Li"}),
                     call("get_conversation_timeline", {"conversation_id": self.catalog["conversations"]["li"]}, "call-2"),
                     AIMessage(content="You replied that the project form was submitted.")])
        trace = run_case(self.path, case, lambda: fake)
        self.assertEqual(trace["total_turns"], 3)
        self.assertEqual(trace["tool_calls"][0]["args"], {"query": "Professor Li"})
        self.assertIn("li-2", context_records(trace))
        score = mechanical(case, trace, self.catalog)
        self.assertEqual(score["required_evidence_recall"], 1)
        self.assertTrue(score["source_integrity"])
        self.assertTrue(trace["database_unchanged"])
        self.assertTrue(score["valid_plan_structural"])

    def test_failed_argument_and_unknown_action_remain_visible_in_trace(self):
        for args in ({}, {"action_id": "missing"}):
            fake = Fake([call("get_action", args), AIMessage(content="Not found.")])
            trace = run_case(self.path, self.cases["history-li"], lambda: fake)
            score = mechanical(self.cases["history-li"], trace, self.catalog)
            self.assertEqual(score["argument_validity"], 0)
            self.assertFalse(trace["tool_calls"][0]["result"]["ok"])

    def test_reference_alone_does_not_count_as_retrieved_message(self):
        fake = Fake([call("get_action", {"action_id": "act-li"}), AIMessage(content="Waiting.")])
        trace = run_case(self.path, self.cases["history-li"], lambda: fake)
        records = context_records(trace)
        self.assertIn("act-li", records)
        self.assertNotIn("li-2", records)

    def test_context_diagnosis_distinguishes_id_recall_from_excerpt_information(self):
        fake = Fake([call("search_evidence", {"query": "Refund receipt"}), AIMessage(content="The reference was not visible.")])
        case = self.cases["bound-excerpt"]
        trace = run_case(self.path, case, lambda: fake)
        score = mechanical(case, trace, self.catalog)
        self.assertEqual(score["required_evidence_recall"], 1)
        self.assertEqual(score["context_fact_availability"], 0)

    def test_timeline_and_history_bounds_exclude_known_late_evidence(self):
        import json
        tools = {t.name: t for t in AssistantReadOnlyToolset(AssistantRetrievalService(self.path)).tools()}
        timeline = json.loads(tools["get_conversation_timeline"].invoke({"conversation_id": self.catalog["conversations"]["symposium"]}))
        self.assertEqual(len(timeline["result"]["messages"]), 20)
        self.assertTrue(timeline["result"]["timeline_may_be_incomplete"])
        self.assertNotIn("sym-29", {m["message_id"] for m in timeline["result"]["messages"]})
        history = json.loads(tools["get_action_history"].invoke({"action_id": "act-symposium"}))
        self.assertNotIn("sym-event-27", {e["event_id"] for e in history["result"]["events"]})

    def test_lexical_probe_separates_vocabulary_mismatch_from_missing_storage(self):
        probes = lexical_probes(self.path)
        self.assertTrue(all(not p["literal_hits"] for p in probes))
        self.assertTrue(all(p["target"] in p["oracle_hits"] for p in probes))

    def test_fabricated_provenance_fails_integrity(self):
        trace = run_case(self.path, self.cases["history-li"], OfflineModel)
        trace["response"]["provenance"] = [{"sourceId": "invented", "sourceType": "email"}]
        score = mechanical(self.cases["history-li"], trace, self.catalog)
        self.assertFalse(score["source_integrity"])

    def test_review_is_bound_to_trace_and_cannot_cite_unretrieved_evidence(self):
        trace = run_case(self.path, self.cases["history-li"], OfflineModel)
        review = {"trace_hash": digest(trace), "covered_facts": [], "claims": [],
                  "primary_failure": "RETRIEVAL_LEXICAL_MISS", "rationale": "No retrieval."}
        validate_review(self.cases["history-li"], trace, review)
        invalid = deepcopy(review)
        invalid["claims"] = [{"text": "User sent it.", "verdict": "supported", "evidence_ids": ["li-2"]}]
        with self.assertRaises(ValueError):
            validate_review(self.cases["history-li"], trace, invalid)
        trace["response"]["answer"] = "Changed after review."
        with self.assertRaises(ValueError):
            validate_review(self.cases["history-li"], trace, review)

    def test_production_bound_is_observed_without_changing_graph(self):
        class Loop(OfflineModel):
            def invoke(self, messages):
                return call("list_actions", {}, str(len(messages)))
        trace = run_case(self.path, self.cases["state-waiting"], Loop)
        self.assertEqual(trace["total_turns"], 6)
        self.assertFalse(trace["tool_calls"][-1]["executed"])
        self.assertTrue(mechanical(self.cases["state-waiting"], trace, self.catalog)["loop_bound_hit"])

    def artifact(self):
        directory = Path(self.temp.name) / "artifact"
        directory.mkdir()
        case = self.cases["history-li"]
        trace = run_case(self.path, case, OfflineModel)
        dataset = {"fixtures": {}, "cases": [case]}
        write_json(directory / "dataset.json", dataset)
        write_json(directory / "manifest.json", {"dataset_hash": digest(dataset), "live": False})
        write_json(directory / "catalog.json", self.catalog)
        write_json(directory / "history-li.trace.json", trace)
        return directory, trace

    def test_unreviewed_answers_are_not_automatically_awarded_semantic_credit(self):
        directory, _ = self.artifact()
        score = summarize(directory)
        self.assertIsNone(score["agent_metrics"]["answer_fact_coverage"])
        self.assertIsNone(score["agent_metrics"]["unsupported_claim_rate"])
        self.assertEqual(score["dataset"]["reviewed_agent_cases"], 0)

    def test_notes_binding_preserves_judgments_and_rejects_stale_run(self):
        directory, trace = self.artifact()
        notes = {"run_fingerprint": fingerprint(directory), "reviewer": "offline test",
                 "method": "explicit fake-trace review", "cases": {"history-li": {
                     "covers": [], "claims": [], "plan": False, "unnecessary": 0,
                     "primary": "TOOL_SELECTION", "rationale": "No tool was selected."}}}
        reviews = bind(directory, notes)
        self.assertEqual(reviews["cases"]["history-li"]["trace_hash"], digest(trace))
        write_json(directory / "reviews.json", reviews)
        score = summarize(directory, directory / "reviews.json")
        self.assertEqual(score["failure_counts"], {"TOOL_SELECTION": 1})
        self.assertEqual(score["agent_metrics"]["answer_fact_coverage"], 0)
        notes["run_fingerprint"] = "different-run"
        with self.assertRaises(ValueError):
            bind(directory, notes)

    def test_failed_review_requires_a_primary_diagnosis(self):
        directory, trace = self.artifact()
        reviews = {"cases": {"history-li": {
            "trace_hash": digest(trace), "covered_facts": [], "claims": [],
            "primary_failure": None, "valid_tool_plan": False, "rationale": "Missing context."}}}
        write_json(directory / "reviews.json", reviews)
        with self.assertRaisesRegex(ValueError, "primary cause"):
            summarize(directory, directory / "reviews.json")

    def test_known_source_with_fabricated_excerpt_fails_integrity(self):
        fake = Fake([call("search_evidence", {"query": "Professor Li"}), AIMessage(content="Found.")])
        trace = run_case(self.path, self.cases["history-li"], lambda: fake)
        self.assertTrue(trace["response"]["provenance"])
        trace["response"]["provenance"][0]["excerpt"] = "Professor Li cancelled all projects."
        self.assertFalse(mechanical(self.cases["history-li"], trace, self.catalog)["source_integrity"])

    def test_committed_baseline_scores_reproduce_without_network(self):
        directory = Path(__file__).resolve().parents[2] / "docs/evaluations/assistant-r3/baseline"
        expected = json.loads((directory / "metrics-final.json").read_text(encoding="utf-8"))
        self.assertEqual(summarize(directory, directory / "reviews-final.json"), expected)
        self.assertEqual(expected["dataset"]["reviewed_agent_cases"], 34)

    def test_committed_live_context_obeys_actual_tool_and_api_bounds(self):
        directory = Path(__file__).resolve().parents[2] / "docs/evaluations/assistant-r3/baseline"
        text_fields = {"goal", "resolution_description", "reason", "reason_code",
                       "subject", "excerpt", "sender_name", "sender_email"}
        def check(value, key=""):
            if isinstance(value, str) and key in text_fields:
                self.assertLessEqual(len(value), 300)
            elif isinstance(value, list):
                for item in value:
                    check(item)
            elif isinstance(value, dict):
                for field, item in value.items():
                    check(item, field)
        for path in directory.glob("*.trace.json"):
            trace = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(trace["database_unchanged"])
            self.assertLessEqual(len(trace["response"]["answer"]), 4000)
            self.assertLessEqual(len(trace["response"]["provenance"]), 40)
            for tool_call in trace["tool_calls"]:
                if tool_call["executed"] and tool_call["result"].get("ok"):
                    result = tool_call["result"]["result"]
                    check(result)
                    for field, limit in (("actions", 50), ("hits", 50), ("events", 20), ("messages", 100)):
                        self.assertLessEqual(len(result.get(field, [])), limit)


if __name__ == "__main__":
    unittest.main()
