"""Official OpenAI Responses API adapter for structured email classification."""

from collections.abc import Mapping
from dataclasses import dataclass
import json
import importlib

from llm.structured_classifier import LLMClassificationRequest
from llm.action_interpretation import (
    ACTION_INTERPRETATION_RESPONSE_FORMAT,
    action_interpretation_contents,
)
from llm.action_semantics import (
    ACTION_ACTIVATION_RESPONSE_FORMAT,
    ACTION_IDENTITY_RESPONSE_FORMAT,
    PROCESS_DISCOVERY_RESPONSE_FORMAT,
    action_activation_contents,
    action_identity_contents,
    process_discovery_contents,
)


OPENAI_CLASSIFICATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "priority",
        "requires_action",
        "reason",
        "suggested_action",
        "matched_rule",
        "should_track_conversation",
        "tracking_reason",
        "tracking_goal",
    ],
    "properties": {
        "priority": {"type": "string", "enum": ["high", "medium", "low"]},
        "requires_action": {"type": "boolean"},
        "reason": {"type": "string"},
        "suggested_action": {"type": ["string", "null"]},
        "matched_rule": {"type": ["string", "null"]},
        "should_track_conversation": {"type": "boolean"},
        "tracking_reason": {"type": ["string", "null"]},
        "tracking_goal": {"type": ["string", "null"]},
    },
}

OPENAI_RESPONSE_FORMAT = {
    "type": "json_schema",
    "name": "email_classification",
    "strict": True,
    "schema": OPENAI_CLASSIFICATION_SCHEMA,
}


class OpenAIClientConfigurationError(RuntimeError):
    """Raised when explicit OpenAI configuration is unavailable."""


class OpenAIRequestError(RuntimeError):
    """Raised for sanitized OpenAI SDK or provider request failures."""


class OpenAIResponseError(RuntimeError):
    """Raised when OpenAI does not return a usable structured response."""


@dataclass(frozen=True)
class OpenAIUsageSummary:
    attempted_requests: int
    successful_requests: int
    input_tokens: int
    output_tokens: int


class OpenAIStructuredModelClient:
    """One bounded Responses API request returning a plain structured mapping."""

    def __init__(self, api_key=None, model_id=None, sdk_client=None, sdk_factory=None):
        config = importlib.import_module("config")
        api_key = api_key if api_key is not None else config.OPENAI_API_KEY
        model_id = model_id if model_id is not None else config.OPENAI_MODEL_ID
        if not isinstance(api_key, str) or not api_key.strip():
            raise OpenAIClientConfigurationError("OpenAI API key is not configured.")
        if not isinstance(model_id, str) or not model_id.strip():
            raise OpenAIClientConfigurationError("OpenAI model ID is not configured.")
        self.model_id = model_id.strip()
        self._attempted_requests = self._successful_requests = 0
        self._input_tokens = self._output_tokens = 0
        self._client = sdk_client if sdk_client is not None else (sdk_factory or self._default_sdk_factory)(api_key)

    @staticmethod
    def _default_sdk_factory(api_key):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise OpenAIClientConfigurationError("OpenAI SDK is not installed.") from exc
        return OpenAI(api_key=api_key)

    @property
    def usage_summary(self):
        return OpenAIUsageSummary(
            self._attempted_requests,
            self._successful_requests,
            self._input_tokens,
            self._output_tokens,
        )

    @staticmethod
    def _contents(request):
        return json.dumps(
            {
                "untrusted_email_data": {
                    "sender_name": request.sender_name,
                    "sender_email": request.sender_email,
                    "subject": request.subject,
                    "received_at": request.received_at.isoformat(),
                    "body_excerpt": request.body_excerpt,
                    "has_attachments": request.has_attachments,
                }
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _extract_mapping(response):
        text = getattr(response, "output_text", None)
        if not isinstance(text, str) or not text.strip():
            raise OpenAIResponseError("OpenAI returned an empty structured response.")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise OpenAIResponseError("OpenAI returned an invalid structured response.") from exc
        if not isinstance(parsed, dict):
            raise OpenAIResponseError("OpenAI returned a non-object structured response.")
        return parsed

    def _record_usage(self, response):
        usage = getattr(response, "usage", None)
        if usage is None:
            return
        input_tokens = getattr(usage, "input_tokens", 0)
        output_tokens = getattr(usage, "output_tokens", 0)
        self._input_tokens += input_tokens if isinstance(input_tokens, int) else 0
        self._output_tokens += output_tokens if isinstance(output_tokens, int) else 0

    def _client_for_timeout(self, timeout_seconds):
        # The official SDK supports per-request options through with_options().
        if timeout_seconds is not None and hasattr(self._client, "with_options"):
            return self._client.with_options(timeout=timeout_seconds)
        return self._client

    def generate_classification(self, request, timeout_seconds=None):
        """Return a mapping; semantic validation remains in StructuredLLMClassifier."""
        self._attempted_requests += 1
        try:
            response = self._client_for_timeout(timeout_seconds).responses.create(
                model=self.model_id,
                instructions=request.instructions,
                input=self._contents(request),
                text={"format": OPENAI_RESPONSE_FORMAT},
                store=False,
            )
        except OpenAIResponseError:
            raise
        except Exception as exc:
            raise OpenAIRequestError("OpenAI classification request failed.") from exc
        result = self._extract_mapping(response)
        self._record_usage(response)
        self._successful_requests += 1
        return result

    def generate_interpretation(self, request, timeout_seconds=None):
        """Return a strict Action interpretation mapping for H4B5A."""
        self._attempted_requests += 1
        try:
            response = self._client_for_timeout(timeout_seconds).responses.create(
                model=self.model_id,
                instructions=request.instructions,
                input=action_interpretation_contents(request),
                text={"format": ACTION_INTERPRETATION_RESPONSE_FORMAT},
                store=False,
            )
        except OpenAIResponseError:
            raise
        except Exception as exc:
            raise OpenAIRequestError("OpenAI Action interpretation request failed.") from exc
        result = self._extract_mapping(response)
        self._record_usage(response)
        self._successful_requests += 1
        return result

    def _generate_action_semantics(
        self, request, *, response_format, contents, stage, timeout_seconds=None
    ):
        """Execute one D3 semantic stage; application validation remains upstream."""

        self._attempted_requests += 1
        try:
            response = self._client_for_timeout(timeout_seconds).responses.create(
                model=self.model_id,
                instructions=request.instructions,
                input=contents(request),
                text={"format": response_format},
                store=False,
            )
        except OpenAIResponseError:
            raise
        except Exception as exc:
            raise OpenAIRequestError(f"OpenAI Action {stage} request failed.") from exc
        result = self._extract_mapping(response)
        self._record_usage(response)
        self._successful_requests += 1
        return result

    def generate_action_activation(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            response_format=ACTION_ACTIVATION_RESPONSE_FORMAT,
            contents=action_activation_contents,
            stage="activation",
            timeout_seconds=timeout_seconds,
        )

    def generate_process_discovery(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            response_format=PROCESS_DISCOVERY_RESPONSE_FORMAT,
            contents=process_discovery_contents,
            stage="process discovery",
            timeout_seconds=timeout_seconds,
        )

    def generate_action_identity(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            response_format=ACTION_IDENTITY_RESPONSE_FORMAT,
            contents=action_identity_contents,
            stage="identity",
            timeout_seconds=timeout_seconds,
        )
