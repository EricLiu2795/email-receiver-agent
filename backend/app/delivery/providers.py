"""Local and externally-configured delivery providers."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from models.digest import Digest


@dataclass(frozen=True)
class DeliveryResult:
    channel: str
    status: str
    detail: str | None = None


class DeliveryError(RuntimeError):
    """Sanitized delivery failure."""

    def __init__(self, message: str, category: str = "delivery_error"):
        super().__init__(message)
        self.category = category


class DeliveryProvider(Protocol):
    channel: str

    def deliver(self, digest: Digest, rendered_text: str, run_id: str) -> DeliveryResult:
        """Deliver a rendered digest without exposing provider details upstream."""


class ConsoleDeliveryProvider:
    channel = "console"

    def deliver(self, digest: Digest, rendered_text: str, run_id: str) -> DeliveryResult:
        print(rendered_text)
        return DeliveryResult(channel=self.channel, status="delivered", detail=run_id)


class FileDeliveryProvider:
    channel = "file"

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def deliver(self, digest: Digest, rendered_text: str, run_id: str) -> DeliveryResult:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(rendered_text, encoding="utf-8")
        return DeliveryResult(channel=self.channel, status="delivered", detail=str(self.path))


class WeComWebhookDeliveryProvider:
    """Official Enterprise WeChat group-bot webhook adapter.

    The webhook URL is supplied explicitly and is never logged. No personal
    WeChat automation is used; this adapter targets an Enterprise WeChat group
    custom bot only.
    """

    channel = "wecom_webhook"

    def __init__(self, webhook_url: str, session=None):
        if not isinstance(webhook_url, str) or not webhook_url.strip():
            raise DeliveryError("WeCom webhook URL is not configured.", category="configuration")
        self._webhook_url = webhook_url.strip()
        self._session = session

    @staticmethod
    def _bounded_text(text: str) -> str:
        encoded = text.encode("utf-8")
        if len(encoded) <= 2048:
            return text
        return encoded[:2048].decode("utf-8", errors="ignore")

    def deliver(self, digest: Digest, rendered_text: str, run_id: str) -> DeliveryResult:
        try:
            if self._session is None:
                import requests
                response = requests.post(
                    self._webhook_url,
                    json={"msgtype": "text", "text": {"content": self._bounded_text(rendered_text)}},
                    timeout=15,
                )
            else:
                response = self._session.post(
                    self._webhook_url,
                    json={"msgtype": "text", "text": {"content": self._bounded_text(rendered_text)}},
                    timeout=15,
                )
            response.raise_for_status()
            payload = response.json()
            if payload.get("errcode") not in (0, None):
                raise DeliveryError("WeCom webhook rejected the message.", category="provider_rejected")
        except DeliveryError:
            raise
        except ImportError as exc:
            raise DeliveryError("Requests is not installed for WeCom delivery.", category="dependency") from exc
        except Exception as exc:
            raise DeliveryError("WeCom webhook request failed.", category="provider_request") from exc
        return DeliveryResult(channel=self.channel, status="delivered", detail=run_id)

