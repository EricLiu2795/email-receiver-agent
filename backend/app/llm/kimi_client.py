"""Moonshot Kimi Chat Completions adapter for structured email classification."""

from dataclasses import dataclass
import importlib
import json

from llm.openai_client import OPENAI_CLASSIFICATION_SCHEMA
from llm.action_interpretation import (
    KIMI_ACTION_INTERPRETATION_RESPONSE_FORMAT,
    action_interpretation_contents,
)
from llm.action_semantics import (
    KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT,
    KIMI_ACTION_IDENTITY_RESPONSE_FORMAT,
    KIMI_PROCESS_DISCOVERY_RESPONSE_FORMAT,
    action_activation_contents,
    action_identity_contents,
    process_discovery_contents,
)


KIMI_CLASSIFICATION_SCHEMA = OPENAI_CLASSIFICATION_SCHEMA
KIMI_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "email_classification",
        "strict": True,
        "schema": KIMI_CLASSIFICATION_SCHEMA,
    },
}
KIMI_K3_REASONING_EFFORTS = {"low", "high", "max"}


class KimiClientConfigurationError(RuntimeError):
    """Raised when explicit Kimi configuration is unavailable or invalid."""


class KimiRequestError(RuntimeError):
    """Raised for sanitized Moonshot SDK or provider request failures."""

    def __init__(self, message, category="provider_request"):
        super().__init__(message)
        self.category = category


class KimiResponseError(RuntimeError):
    """Raised when Kimi does not return a usable structured completion."""

    def __init__(self, message, category="malformed_json"):
        super().__init__(message)
        self.category = category


@dataclass(frozen=True)
class KimiUsageSummary:
    attempted_requests: int
    successful_requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    usage_available: bool = False


class KimiStructuredModelClient:
    """One Chat Completions request using Moonshot's OpenAI-compatible API."""

    def __init__(
        self,
        api_key=None,
        base_url=None,
        model_id=None,
        reasoning_effort=None,
        sdk_client=None,
        sdk_factory=None,
    ):
        config = importlib.import_module("config")
        api_key = api_key if api_key is not None else config.MOONSHOT_API_KEY
        base_url = base_url if base_url is not None else config.KIMI_BASE_URL
        model_id = model_id if model_id is not None else config.KIMI_MODEL_ID
        reasoning_effort = (
            reasoning_effort if reasoning_effort is not None else config.KIMI_REASONING_EFFORT
        )
        if not isinstance(api_key, str) or not api_key.strip():
            raise KimiClientConfigurationError("Moonshot API key is not configured.")
        if not isinstance(base_url, str) or not base_url.strip():
            raise KimiClientConfigurationError("Kimi base URL is not configured.")
        if not isinstance(model_id, str) or not model_id.strip():
            raise KimiClientConfigurationError("Kimi model ID is not configured.")
        if not isinstance(reasoning_effort, str) or not reasoning_effort.strip():
            raise KimiClientConfigurationError("Kimi reasoning effort is not configured.")

        self.model_id = model_id.strip()
        self.base_url = base_url.strip()
        self.reasoning_effort = reasoning_effort.strip().lower()
        if self.model_id == "kimi-k3" and self.reasoning_effort not in KIMI_K3_REASONING_EFFORTS:
            raise KimiClientConfigurationError("Kimi K3 reasoning effort must be low, high, or max.")
        self._attempted_requests = self._successful_requests = 0
        self._prompt_tokens = self._completion_tokens = self._total_tokens = 0
        self._usage_available = False
        self._last_transport = "streaming"
        self._client = (
            sdk_client
            if sdk_client is not None
            else (sdk_factory or self._default_sdk_factory)(api_key, self.base_url)
        )

    @staticmethod
    def _default_sdk_factory(api_key, base_url):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise KimiClientConfigurationError("OpenAI SDK is not installed.") from exc
        return OpenAI(api_key=api_key, base_url=base_url)

    @property
    def usage_summary(self):
        return KimiUsageSummary(
            self._attempted_requests,
            self._successful_requests,
            self._prompt_tokens,
            self._completion_tokens,
            self._total_tokens,
            self._usage_available,
        )

    @property
    def transport_mode(self):
        return self._last_transport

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
    def _parse_content(content):
        if not isinstance(content, str) or not content.strip():
            raise KimiResponseError("Kimi returned empty structured content.", category="empty_stream")
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise KimiResponseError("Kimi returned invalid structured content.", category="malformed_json") from exc
        if not isinstance(parsed, dict):
            raise KimiResponseError("Kimi returned a non-object structured response.")
        return parsed

    @classmethod
    def _extract_mapping(cls, completion):
        choices = getattr(completion, "choices", None)
        if not isinstance(choices, (list, tuple)) or not choices:
            raise KimiResponseError("Kimi returned no completion choices.", category="empty_stream")
        message = getattr(choices[0], "message", None)
        return cls._parse_content(getattr(message, "content", None))

    def _consume_stream(self, stream):
        content_parts = []
        saw_chunk = False
        for chunk in stream:
            saw_chunk = True
            self._record_usage(chunk)
            choices = getattr(chunk, "choices", None)
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            content = getattr(delta, "content", None)
            if isinstance(content, str):
                content_parts.append(content)
        if not saw_chunk or not content_parts:
            raise KimiResponseError("Kimi returned an empty stream.", category="empty_stream")
        return self._parse_content("".join(content_parts).strip())

    def _record_usage(self, completion):
        usage = getattr(completion, "usage", None)
        if usage is None:
            return
        self._usage_available = True
        prompt_tokens = getattr(usage, "prompt_tokens", 0)
        completion_tokens = getattr(usage, "completion_tokens", 0)
        total_tokens = getattr(usage, "total_tokens", 0)
        self._prompt_tokens += prompt_tokens if isinstance(prompt_tokens, int) else 0
        self._completion_tokens += completion_tokens if isinstance(completion_tokens, int) else 0
        self._total_tokens += total_tokens if isinstance(total_tokens, int) else 0

    def _client_for_timeout(self, timeout_seconds):
        if timeout_seconds is not None and hasattr(self._client, "with_options"):
            return self._client.with_options(timeout=timeout_seconds)
        return self._client

    def _request_parameters(self, request):
        parameters = {
            "model": self.model_id,
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": self._contents(request)},
            ],
            "response_format": KIMI_RESPONSE_FORMAT,
        }
        if self.model_id == "kimi-k2.6":
            # Classification does not need K2.6's reasoning stream.
            # Moonshot-specific fields travel through the OpenAI SDK's
            # provider-extension boundary, rather than as top-level SDK args.
            parameters["extra_body"] = {"thinking": {"type": "disabled"}}
        elif self.model_id == "kimi-k3":
            # K3 always reasons; only its supported effort setting is supplied.
            parameters["reasoning_effort"] = self.reasoning_effort
        return parameters

    @staticmethod
    def _transport_error_category(exc):
        name = type(exc).__name__.lower()
        text = str(exc).lower()
        if "timeout" in name or "timeout" in text:
            return "timeout"
        if "rate" in name or "rate" in text or "429" in text:
            return "rate_limit"
        if "quota" in name or "quota" in text or "insufficient" in text:
            return "quota_error"
        if "permission" in name or "forbidden" in name or "403" in text:
            return "permission_error"
        if "auth" in name or "unauthorized" in name or "401" in text:
            return "authentication_error"
        if "invalid" in name or "badrequest" in name or "400" in text:
            return "invalid_request"
        if "connection" in name or "connect" in text or "network" in text:
            return "connection_error"
        return "provider_request"

    def generate_classification(self, request, timeout_seconds=None):
        """Return a plain mapping; application semantic validation remains upstream."""
        self._attempted_requests += 1
        self._last_transport = "streaming"
        try:
            parameters = self._request_parameters(request)
            parameters.update({"stream": True, "stream_options": {"include_usage": True}})
            stream = self._client_for_timeout(timeout_seconds).chat.completions.create(
                **parameters
            )
        except Exception as exc:
            raise KimiRequestError(
                "Kimi classification request failed.",
                category=self._transport_error_category(exc),
            ) from exc
        try:
            result = self._consume_stream(stream)
        except KimiResponseError:
            raise
        except Exception as exc:
            raise KimiRequestError(
                "Kimi streaming response failed.",
                category=self._transport_error_category(exc),
            ) from exc
        self._successful_requests += 1
        return result

    def generate_interpretation(self, request, timeout_seconds=None):
        """Return a strict Action interpretation mapping for H4B5A."""
        self._attempted_requests += 1
        self._last_transport = "streaming"
        parameters = {
            "model": self.model_id,
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": action_interpretation_contents(request)},
            ],
            "response_format": KIMI_ACTION_INTERPRETATION_RESPONSE_FORMAT,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.model_id == "kimi-k2.6":
            parameters["extra_body"] = {"thinking": {"type": "disabled"}}
        elif self.model_id == "kimi-k3":
            parameters["reasoning_effort"] = self.reasoning_effort
        try:
            stream = self._client_for_timeout(timeout_seconds).chat.completions.create(**parameters)
        except Exception as exc:
            raise KimiRequestError(
                "Kimi Action interpretation request failed.",
                category=self._transport_error_category(exc),
            ) from exc
        try:
            result = self._consume_stream(stream)
        except KimiResponseError:
            raise
        except Exception as exc:
            raise KimiRequestError(
                "Kimi Action interpretation streaming response failed.",
                category=self._transport_error_category(exc),
            ) from exc
        self._successful_requests += 1
        return result

    def _generate_action_semantics(
        self, request, *, response_format, contents, stage, timeout_seconds=None
    ):
        """Execute one streamed D3 semantic stage without validating domain meaning."""

        self._attempted_requests += 1
        self._last_transport = "streaming"
        parameters = {
            "model": self.model_id,
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": contents(request)},
            ],
            "response_format": response_format,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.model_id == "kimi-k2.6":
            parameters["extra_body"] = {"thinking": {"type": "disabled"}}
        elif self.model_id == "kimi-k3":
            parameters["reasoning_effort"] = self.reasoning_effort
        try:
            stream = self._client_for_timeout(timeout_seconds).chat.completions.create(**parameters)
        except Exception as exc:
            raise KimiRequestError(
                f"Kimi Action {stage} request failed.",
                category=self._transport_error_category(exc),
            ) from exc
        try:
            result = self._consume_stream(stream)
        except KimiResponseError:
            raise
        except Exception as exc:
            raise KimiRequestError(
                f"Kimi Action {stage} streaming response failed.",
                category=self._transport_error_category(exc),
            ) from exc
        self._successful_requests += 1
        return result

    def generate_action_activation(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            response_format=KIMI_ACTION_ACTIVATION_RESPONSE_FORMAT,
            contents=action_activation_contents,
            stage="activation",
            timeout_seconds=timeout_seconds,
        )

    def generate_process_discovery(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            response_format=KIMI_PROCESS_DISCOVERY_RESPONSE_FORMAT,
            contents=process_discovery_contents,
            stage="process discovery",
            timeout_seconds=timeout_seconds,
        )

    def generate_action_identity(self, request, timeout_seconds=None):
        return self._generate_action_semantics(
            request,
            response_format=KIMI_ACTION_IDENTITY_RESPONSE_FORMAT,
            contents=action_identity_contents,
            stage="identity",
            timeout_seconds=timeout_seconds,
        )
