"""Minimal LangGraph runtime spike for the Personal Action Assistant.

This module owns orchestration only. The caller injects a chat model, while
read-only tools are supplied by ``AssistantReadOnlyToolset``. No provider is
constructed or called at import time, and no production UI path uses this
runtime yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition


DEFAULT_MAX_MODEL_TURNS = 6
SAFETY_BOUND_MESSAGE = (
    "I stopped after the Assistant's safety limit. The available read-only "
    "context may be incomplete; please narrow the question and try again."
)


class ToolCallingChatModel(Protocol):
    """Small model seam required by the graph; fake models can implement it."""

    def bind_tools(self, tools: Sequence[BaseTool]) -> Any:
        """Return a model runnable that can emit standardized tool calls."""

    def invoke(self, messages: Sequence[BaseMessage]) -> BaseMessage:
        """Return one assistant message, optionally containing tool calls."""


class AssistantGraphState(MessagesState):
    """Messages plus an internal model-invocation counter."""

    model_turns: int


def _has_tool_calls(message: BaseMessage) -> bool:
    return bool(getattr(message, "tool_calls", None))


def _validate_max_turns(max_model_turns: int) -> int:
    if isinstance(max_model_turns, bool) or not isinstance(max_model_turns, int) or max_model_turns <= 0:
        raise ValueError("max_model_turns must be a positive integer.")
    return max_model_turns


def build_assistant_graph(
    model: ToolCallingChatModel,
    tools: Sequence[BaseTool],
    *,
    max_model_turns: int = DEFAULT_MAX_MODEL_TURNS,
):
    """Compile ``assistant_model -> ToolNode -> assistant_model`` orchestration."""
    max_model_turns = _validate_max_turns(max_model_turns)
    if not tools:
        raise ValueError("At least one read-only tool is required.")
    bound_model = model.bind_tools(list(tools))

    def assistant_model(state: AssistantGraphState) -> dict[str, Any]:
        turns = state.get("model_turns", 0)
        if turns >= max_model_turns:
            return {"messages": [AIMessage(content=SAFETY_BOUND_MESSAGE)], "model_turns": turns}
        response = bound_model.invoke(state["messages"])
        next_turn = turns + 1
        # Never leave the graph ending on an unexecuted tool call when the
        # safety budget is exhausted. Return a bounded user-facing response.
        if next_turn >= max_model_turns and _has_tool_calls(response):
            response = AIMessage(content=SAFETY_BOUND_MESSAGE)
        return {"messages": [response], "model_turns": next_turn}

    def route_after_model(state: AssistantGraphState):
        if state.get("model_turns", 0) >= max_model_turns:
            return END
        return tools_condition(state)

    builder = StateGraph(AssistantGraphState)
    builder.add_node("assistant_model", assistant_model)
    builder.add_node("tools", ToolNode(list(tools), handle_tool_errors=True))
    builder.add_edge(START, "assistant_model")
    builder.add_conditional_edges("assistant_model", route_after_model)
    builder.add_edge("tools", "assistant_model")
    return builder.compile()


@dataclass
class AssistantLangGraphRuntime:
    """Convenience wrapper around the compiled, dependency-injected graph."""

    graph: Any
    max_model_turns: int

    @classmethod
    def create(
        cls,
        model: ToolCallingChatModel,
        tools: Sequence[BaseTool],
        *,
        max_model_turns: int = DEFAULT_MAX_MODEL_TURNS,
    ) -> "AssistantLangGraphRuntime":
        bound = _validate_max_turns(max_model_turns)
        return cls(build_assistant_graph(model, tools, max_model_turns=bound), bound)

    def invoke(self, question: str) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question must be non-empty text.")
        return self.graph.invoke(
            {"messages": [HumanMessage(content=question.strip())], "model_turns": 0},
            config={"recursion_limit": self.max_model_turns * 2 + 2},
        )


def create_openai_compatible_chat_model(
    *,
    api_key: str,
    base_url: str,
    model: str,
    **kwargs: Any,
) -> ToolCallingChatModel:
    """Create the prospective OpenAI-compatible model seam without invoking it."""
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(api_key=api_key, base_url=base_url, model=model, **kwargs)


__all__ = [
    "AssistantGraphState",
    "AssistantLangGraphRuntime",
    "DEFAULT_MAX_MODEL_TURNS",
    "SAFETY_BOUND_MESSAGE",
    "ToolCallingChatModel",
    "build_assistant_graph",
    "create_openai_compatible_chat_model",
]
