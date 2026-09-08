"""Offline tests for the evaluation harness, not an agent quality benchmark."""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from langchain_core.messages import AIMessage
from evaluation.assistant_eval.dataset import cases, seed, validate_dataset
from evaluation.assistant_eval.runner import run_case, digest, OfflineModel, lexical_probes
from evaluation.assistant_eval.metrics import mechanical, context_records, validate_review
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


if __name__ == "__main__":
    unittest.main()
