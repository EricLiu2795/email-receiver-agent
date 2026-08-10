"""Separate open-ended chat seam; it is not the structured email classifier."""

from typing import Protocol


class ChatAgent(Protocol):
    def respond(self, text: str, conversation_id: str) -> str:
        """Return a text response without executing message-provided commands."""


class MockChatAgent:
    def __init__(self, response: str = "这是个人 WeChat side experiment 的离线聊天回复。"):
        self.response = response
        self.calls: list[tuple[str, str]] = []

    def respond(self, text: str, conversation_id: str) -> str:
        self.calls.append((text, conversation_id))
        return self.response

