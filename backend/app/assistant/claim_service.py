"""Explicit experimental service; commands and all retrieval semantics inherited."""

from datetime import timezone

from assistant.claim_runtime import build_claim_graph
from assistant.langgraph_runtime import AssistantLangGraphRuntime, SAFETY_BOUND_MESSAGE
from assistant.service import (AssistantService, AssistantUnavailableError, SYSTEM_INSTRUCTION,
                               _sources, payloads_to_result)


class ClaimValidatedAssistantService(AssistantService):
    def __init__(self, retrieval, *, reporter_factory=None, observer=None, **kwargs):
        super().__init__(retrieval, **kwargs)
        self.reporter_factory = reporter_factory or self.model_factory
        self.observer = observer

    def _agent(self, query, previous_queries):
        try:
            today = self.clock().astimezone(timezone.utc).date().isoformat()
            finder = AssistantLangGraphRuntime.create(
                self.model_factory(), self.tools, max_model_turns=self.max_model_turns,
                system_instruction=SYSTEM_INSTRUCTION + "\nCurrent UTC date: " + today)
            graph = build_claim_graph(finder, self.reporter_factory, today=today, observer=self.observer)
            state = graph.invoke({"question": query, "previous_queries": previous_queries},
                                 config={"recursion_limit": self.max_model_turns * 2 + 8, "callbacks": []})
        except AssistantUnavailableError as exc:
            return self._response(str(exc), "agent", error={"code": "not_configured", "message": str(exc)})
        except Exception:
            message = "The Assistant could not validate an answer. Try a slash command or narrow the question."
            return self._response(message, "agent", error={"code": "agent_unavailable", "message": message})
        validation = state["validation"]
        payloads = state["payloads"]
        error = None if state["packet"].retrieval_complete else {"code": "safety_limit", "message": SAFETY_BOUND_MESSAGE}
        return self._response(
            validation.answer, "agent", _sources(payloads_to_result(payloads)), error=error,
            runtime="claim-validation", model_turns=state["finder_state"]["model_turns"] + 1,
            tools_called=[p.get("operation") for p in payloads], sources_are_retrieved_context=True,
            accepted_claims=sum(d.accepted for d in validation.decisions),
            rejected_claims=sum(not d.accepted for d in validation.decisions))
