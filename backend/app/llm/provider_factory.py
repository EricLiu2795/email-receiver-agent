"""Small provider selector for explicit structured-model client construction."""

from llm.gemini_client import GeminiStructuredModelClient
from llm.kimi_client import KimiStructuredModelClient
from llm.openai_client import OpenAIStructuredModelClient


SUPPORTED_LLM_PROVIDERS = {"gemini", "kimi", "openai"}


class LLMProviderConfigurationError(ValueError):
    """Raised when a requested structured-model provider is unsupported."""


def configured_structured_model_identity(provider=None):
    """Resolve the selected provider/model without constructing an SDK client."""

    import config

    normalized = normalize_llm_provider(provider or config.LLM_PROVIDER)
    model_id = {
        "openai": config.OPENAI_MODEL_ID,
        "kimi": config.KIMI_MODEL_ID,
        "gemini": config.GEMINI_MODEL_ID,
    }[normalized]
    return normalized, model_id


def normalize_llm_provider(provider):
    if not isinstance(provider, str) or not provider.strip():
        raise LLMProviderConfigurationError("LLM_PROVIDER must select a supported provider.")
    normalized = provider.strip().lower()
    if normalized not in SUPPORTED_LLM_PROVIDERS:
        supported = ", ".join(sorted(SUPPORTED_LLM_PROVIDERS))
        raise LLMProviderConfigurationError(
            f"Unsupported LLM provider: {normalized}. Supported providers: {supported}."
        )
    return normalized


def create_structured_model_client(provider, **adapter_kwargs):
    """Create only the selected provider adapter; credentials remain adapter-local."""
    normalized = normalize_llm_provider(provider)
    if normalized == "openai":
        return OpenAIStructuredModelClient(**adapter_kwargs)
    if normalized == "kimi":
        return KimiStructuredModelClient(**adapter_kwargs)
    return GeminiStructuredModelClient(**adapter_kwargs)
