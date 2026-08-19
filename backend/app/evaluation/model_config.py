"""Minimal model-evaluation configuration for the frozen H4 comparison.

Frozen experiment rule: only the semantic MODEL may change.  Prompts, provider
schemas, gold, and scoring definitions are untouched.  This module describes
the model + reasoning configuration; the existing Kimi client owns the
wire-level adaptation (K2.6 -> thinking disabled, K3 -> reasoning_effort).
"""

from __future__ import annotations

from dataclasses import dataclass, asdict


KIMI_K2_6 = "kimi-k2.6"
KIMI_K3 = "kimi-k3"
KIMI_K3_REASONING_EFFORTS = frozenset({"low", "high", "max"})
DEFAULT_KIMI_BASE_URL = "https://api.moonshot.ai/v1"


@dataclass(frozen=True)
class ModelConfig:
    """One semantic-model evaluation configuration (provider + model + effort)."""

    provider: str
    model_id: str
    reasoning_effort: str | None = None

    def __post_init__(self):
        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("ModelConfig provider must be non-empty text.")
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            raise ValueError("ModelConfig model_id must be non-empty text.")
        if self.model_id == KIMI_K3:
            effort = self.reasoning_effort or "max"
            if effort not in KIMI_K3_REASONING_EFFORTS:
                raise ValueError(
                    f"Kimi K3 reasoning_effort must be one of {sorted(KIMI_K3_REASONING_EFFORTS)}."
                )
            object.__setattr__(self, "reasoning_effort", effort)
        else:
            object.__setattr__(self, "reasoning_effort", None)

    # -- environment wiring for the frozen evaluator (config.py reads these at import) --
    def env_overrides(self, base_url: str = DEFAULT_KIMI_BASE_URL) -> dict[str, str]:
        overrides = {
            "LLM_PROVIDER": self.provider,
            "KIMI_MODEL_ID": self.model_id,
            "KIMI_BASE_URL": base_url,
        }
        if self.model_id == KIMI_K3:
            overrides["KIMI_REASONING_EFFORT"] = self.reasoning_effort or "max"
        else:
            overrides["KIMI_REASONING_EFFORT"] = "low"
        return overrides

    def client_kwargs(self) -> dict:
        """Explicit client construction kwargs (api key is injected by the caller)."""
        return {
            "model_id": self.model_id,
            "reasoning_effort": self.reasoning_effort,
        }

    @property
    def reasoning_configuration(self) -> str:
        if self.model_id == KIMI_K3:
            return f"reasoning_effort={self.reasoning_effort or 'max'}"
        return "thinking=disabled"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> "ModelConfig":
        return cls(value["provider"], value["model_id"], value.get("reasoning_effort"))
