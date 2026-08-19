"""Deterministic tests for the model-evaluator configuration + comparison layer.

No live Kimi calls.  Covers: ModelConfig serialization (K3 vs unchanged K2.6),
no prompt/schema mutation, artifact loading, comparison output, latency/token
handling, and unavailable-model handling.
"""

import json
from pathlib import Path
import sys
import tempfile
import unittest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))


from evaluation.model_config import KIMI_K2_6, KIMI_K3, ModelConfig  # noqa: E402
from evaluation.model_evaluator import (  # noqa: E402
    compare, load_baseline, load_result, persist_result, run_live,
)
from llm.action_semantics import ACTION_ACTIVATION_SCHEMA  # noqa: E402


def _fixture_output(root: Path) -> Path:
    """Write a compact synthetic run artifact (scores.json + predictions.jsonl)."""
    out = root / "run"
    out.mkdir(parents=True, exist_ok=True)
    cases = [
        {"case_id": "c1", "detection": {"gold": True, "predicted": True},
         "activation_correct": 1, "unsafe_events": [], "other_party_owner_correct": 1,
         "other_party_owner_evaluated": 1, "user_owner_correct": 0, "user_owner_evaluated": 0,
         "provider_error": None},
        {"case_id": "c2", "detection": {"gold": False, "predicted": False},
         "activation_correct": 1, "unsafe_events": [], "provider_error": None},
        {"case_id": "c3", "detection": {"gold": False, "predicted": True},
         "activation_correct": 0, "unsafe_events": [{"unsafe_category": "terminal_reactivation"}],
         "provider_error": None},
    ]
    scores = {
        "metadata": {"provider": "kimi", "model_id": "kimi-k2.6", "unique_live_calls": 3,
                     "actual_semantic_stage_calls": 4, "provider_failures": 1},
        "modes": {"production_context": {"summary": {
            "activation_accuracy": 0.667,
            "action_detection": {"precision": 1.0, "recall": 1.0, "f1": 1.0},
            "exact_action_count_accuracy": 1.0, "lifecycle_accuracy": 1.0,
            "next_step_owner_accuracy": 1.0, "user_owner_accuracy": 0.0,
            "other_party_owner_accuracy": 1.0, "deadline_exact_value_accuracy": 1.0,
            "evidence": {"f1": 1.0}, "unsafe_mutation_count": 1,
        }, "cases": cases}},
    }
    (out / "scores.json").write_text(json.dumps(scores, ensure_ascii=False), encoding="utf-8")
    predictions = [
        {"case_id": "c1", "latency_seconds": 1.0, "token_usage": {"prompt_tokens": 100, "completion_tokens": 10}, "provider_error": None, "validation_category": None},
        {"case_id": "c2", "latency_seconds": 2.0, "token_usage": {"prompt_tokens": 200, "completion_tokens": 20}, "provider_error": None, "validation_category": None},
        {"case_id": "c3", "latency_seconds": 3.0, "token_usage": {"prompt_tokens": 300, "completion_tokens": 30}, "provider_error": "malformed_json", "validation_category": None},
        {"case_id": "c4", "latency_seconds": 4.0, "token_usage": {"prompt_tokens": 400, "completion_tokens": 40}, "provider_error": None, "validation_category": "missing_field"},
    ]
    (out / "predictions.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in predictions) + "\n",
        encoding="utf-8",
    )
    return out


class ModelConfigTests(unittest.TestCase):
    def test_k3_max_config_serialization(self):
        config = ModelConfig("kimi", KIMI_K3, "max")
        self.assertEqual(config.reasoning_configuration, "reasoning_effort=max")
        env = config.env_overrides()
        self.assertEqual(env["KIMI_MODEL_ID"], "kimi-k3")
        self.assertEqual(env["KIMI_REASONING_EFFORT"], "max")
        self.assertEqual(env["LLM_PROVIDER"], "kimi")
        self.assertEqual(config.client_kwargs()["reasoning_effort"], "max")
        self.assertEqual(ModelConfig.from_dict(config.to_dict()), config)

    def test_k3_defaults_to_max(self):
        config = ModelConfig("kimi", KIMI_K3)
        self.assertEqual(config.reasoning_effort, "max")

    def test_k3_invalid_effort_rejected(self):
        with self.assertRaises(ValueError):
            ModelConfig("kimi", KIMI_K3, "ultra")

    def test_k26_configuration_remains_unchanged(self):
        config = ModelConfig("kimi", KIMI_K2_6)
        self.assertEqual(config.reasoning_configuration, "thinking=disabled")
        env = config.env_overrides()
        self.assertEqual(env["KIMI_MODEL_ID"], "kimi-k2.6")
        self.assertEqual(env["KIMI_REASONING_EFFORT"], "low")
        self.assertIsNone(config.reasoning_effort)

    def test_no_prompt_or_schema_mutation(self):
        # The frozen activation schema is untouched by the evaluator layer.
        reason_codes = ACTION_ACTIVATION_SCHEMA["properties"]["reason_codes"]
        self.assertEqual(
            set(reason_codes["items"]["enum"]),
            {"user_action_required", "material_user_risk", "user_process_initiation",
             "passive_notification", "informational_only", "unclear"},
        )
        self.assertTrue(ACTION_ACTIVATION_SCHEMA["additionalProperties"] is False)


class ModelEvaluatorTests(unittest.TestCase):
    def test_load_result_normalizes_metrics(self):
        with tempfile.TemporaryDirectory() as root:
            out = _fixture_output(Path(root))
            config = ModelConfig("kimi", "kimi-k2.6")
            result = load_result(out, config)
            self.assertEqual(result.model_id, "kimi-k2.6")
            self.assertEqual(result.quality.active_recall, 1.0)      # 1/1 gold-true
            self.assertEqual(result.quality.dormant_specificity, 0.5)  # 1 TN / 2 dormant
            self.assertEqual(result.quality.unsafe_mutation_count, 1)
            self.assertEqual(result.quality.terminal_reactivation_count, 1)
            self.assertEqual(result.performance.prompt_tokens, 1000)
            self.assertEqual(result.performance.completion_tokens, 100)
            self.assertEqual(result.performance.latency_mean_s, 2.5)
            self.assertEqual(result.performance.latency_p95_s, 4.0)
            self.assertEqual(result.provider.schema_failures, 1)
            self.assertEqual(result.provider.malformed_json, 1)
            self.assertIsNone(result.performance.cost_usd)

    def test_load_baseline_infers_config_from_artifact(self):
        with tempfile.TemporaryDirectory() as root:
            out = _fixture_output(Path(root))
            baseline = load_baseline(out)
            self.assertEqual(baseline.model_id, "kimi-k2.6")
            self.assertEqual(baseline.reasoning_configuration, "thinking=disabled")

    def test_compare_produces_normalized_deltas(self):
        with tempfile.TemporaryDirectory() as root:
            out = _fixture_output(Path(root))
            baseline = load_baseline(out)
            current = load_result(out, ModelConfig("kimi", "kimi-k3", "max"))
            comparison = compare(baseline, current)
            self.assertEqual(comparison["models"]["current"], "kimi-k3")
            self.assertIn("detection_f1", comparison["quality"])
            self.assertIn("unsafe_mutation_count", comparison["safety"])
            self.assertIn("latency_mean_s", comparison["performance"])

    def test_persist_result_round_trips(self):
        with tempfile.TemporaryDirectory() as root:
            out = _fixture_output(Path(root))
            result = load_baseline(out)
            saved = persist_result(result, Path(root) / "result.json")
            self.assertTrue(saved.exists())
            data = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(data["model_id"], "kimi-k2.6")

    def test_unavailable_model_result_raises(self):
        with tempfile.TemporaryDirectory() as root:
            empty = Path(root) / "empty"
            empty.mkdir()
            with self.assertRaises(FileNotFoundError):
                load_result(empty, ModelConfig("kimi", "kimi-k3", "max"))


if __name__ == "__main__":
    unittest.main()
