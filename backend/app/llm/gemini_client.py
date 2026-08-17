"""Official Google GenAI SDK adapter for structured email classification."""

from collections.abc import Mapping
from dataclasses import dataclass
import json
import importlib

from llm.structured_classifier import LLMClassificationRequest
from llm.action_interpretation import (
    GEMINI_ACTION_INTERPRETATION_CONFIG,
    action_interpretation_contents,
)
from llm.action_semantics import (
    GEMINI_ACTION_ACTIVATION_CONFIG,
    GEMINI_ACTION_IDENTITY_CONFIG,
    GEMINI_PROCESS_DISCOVERY_CONFIG,
    action_activation_contents,
    action_identity_contents,
    process_discovery_contents,
)


GEMINI_CLASSIFICATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": [
        "priority", "requires_action", "reason", "suggested_action", "matched_rule",
        "should_track_conversation", "tracking_reason", "tracking_goal",
    ],
    "properties": {
        "priority": {"type": "string", "enum": ["high", "medium", "low"]},
        "requires_action": {"type": "boolean"}, "reason": {"type": "string"},
        "suggested_action": {"type": ["string", "null"]}, "matched_rule": {"type": ["string", "null"]},
        "should_track_conversation": {"type": "boolean"},
        "tracking_reason": {"type": ["string", "null"]},
        "tracking_goal": {"type": ["string", "null"]},
    },
}


class GeminiClientConfigurationError(RuntimeError):
    """Raised when explicit Gemini configuration is unavailable."""


class GeminiRequestError(RuntimeError):
    """Raised for sanitized Gemini SDK or provider request failures."""


class GeminiResponseError(RuntimeError):
    """Raised when Gemini does not return a usable structured object."""


@dataclass(frozen=True)
class GeminiUsageSummary:
    attempted_requests: int
    successful_requests: int
    input_tokens: int
    output_tokens: int


class GeminiStructuredModelClient:
    """One-request adapter using Google GenAI JSON-schema structured output."""

    def __init__(self, api_key=None, model_id=None, sdk_client=None, sdk_factory=None):
        config = importlib.import_module("config")
        api_key = api_key if api_key is not None else config.GEMINI_API_KEY
        model_id = model_id if model_id is not None else config.GEMINI_MODEL_ID
        if not isinstance(api_key, str) or not api_key.strip():
            raise GeminiClientConfigurationError("Gemini API key is not configured.")
        if not isinstance(model_id, str) or not model_id.strip():
            raise GeminiClientConfigurationError("Gemini model ID is not configured.")
        self.model_id = model_id.strip()
        self._attempted_requests = self._successful_requests = 0
        self._input_tokens = self._output_tokens = 0
        self._client = sdk_client if sdk_client is not None else (sdk_factory or self._default_sdk_factory)(api_key)

    @staticmethod
    def _default_sdk_factory(api_key):
        try:
            from google import genai
        except ImportError as exc:
            raise GeminiClientConfigurationError("Google GenAI SDK is not installed.") from exc
        return genai.Client(api_key=api_key)

    @property
    def usage_summary(self):
        return GeminiUsageSummary(self._attempted_requests, self._successful_requests, self._input_tokens, self._output_tokens)

    @staticmethod
    def _contents(request):
        return json.dumps({"untrusted_email_data": {
            "sender_name": request.sender_name, "sender_email": request.sender_email,
            "subject": request.subject, "received_at": request.received_at.isoformat(),
            "body_excerpt": request.body_excerpt, "has_attachments": request.has_attachments,
        }}, ensure_ascii=False)

    @staticmethod
    def _extract_mapping(response):
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, Mapping):
            return dict(parsed)
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise GeminiResponseError("Gemini returned an empty structured response.")
        try:
            parsed_text = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GeminiResponseError("Gemini returned an invalid structured response.") from exc
        if not isinstance(parsed_text, dict):
            raise GeminiResponseError("Gemini returned a non-object structured response.")
        return parsed_text

    def _record_usage(self, response):
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return
        input_tokens = getattr(usage, "prompt_token_count", 0)
        output_tokens = getattr(usage, "candidates_token_count", 0)
        self._input_tokens += input_tokens if isinstance(input_tokens, int) else 0
        self._output_tokens += output_tokens if isinstance(output_tokens, int) else 0

    def generate_classification(self, request, timeout_seconds=None):
        """Return a plain mapping; application semantic validation remains upstream.

        The current SDK call here has no stable per-request timeout argument across
        supported SDK versions, so timeout_seconds is intentionally not enforced.
        """
        self._attempted_requests += 1
        config = {"system_instruction": request.instructions, "response_mime_type": "application/json", "response_json_schema": GEMINI_CLASSIFICATION_SCHEMA, "temperature": 0}
        try:
            response = self._client.models.generate_content(model=self.model_id, contents=self._contents(request), config=config)
        except Exception as exc:
            raise GeminiRequestError("Gemini classification request failed.") from exc
        result = self._extract_mapping(response)
        self._record_usage(response)
        self._successful_requests += 1
        return result

    def generate_interpretation(self, request, timeout_seconds=None):
        """Return a strict Action interpretation mapping for H4B5A."""
        self._attempted_requests += 1
        config = {
            "system_instruction": request.instructions,
            **GEMINI_ACTION_INTERPRETATION_CONFIG,
        }
        try:
            response = self._client.models.generate_content(
                model=self.model_id,
                contents=action_interpretation_contents(request),
                config=config,
            )
        except Exception as exc:
            raise GeminiRequestError("Gemini Action interpretation request failed.") from exc
        result = self._extract_mapping(response)
        self._record_usage(response)
        self._successful_requests += 1
        return result

    def _generate_action_semantics(self, request, *, stage_config, contents, stage):
        """Execute one D3 semantic stage; strict application validation stays upstream."""

        self._attempted_requests += 1
        config = {"system_instruction": request.instructions, **stage_config}
        try:
            response = self._client.models.generate_content(
                model=self.model_id,
                contents=contents(request),
                config=config,
            )
        except Exception as exc:
            raise GeminiRequestError(f"Gemini Action {stage} request failed.") from exc
        result = self._extract_mapping(response)
        self._record_usage(response)
        self._successful_requests += 1
        return result

    def generate_action_activation(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            stage_config=GEMINI_ACTION_ACTIVATION_CONFIG,
            contents=action_activation_contents,
            stage="activation",
        )

    def generate_process_discovery(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            stage_config=GEMINI_PROCESS_DISCOVERY_CONFIG,
            contents=process_discovery_contents,
            stage="process discovery",
        )

    def generate_action_identity(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            stage_config=GEMINI_ACTION_IDENTITY_CONFIG,
            contents=action_identity_contents,
            stage="identity",
        )
