"""Shortening a long conversation without losing what the operator said."""

from typing import Any

from langchain.agents.middleware import SummarizationMiddleware
from langchain.messages import AnyMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately

# Where a summary keeps the operator's messages, for the summary that replaces it.
_OPERATOR_MESSAGES = "operator_messages"


def is_summary(message: Any) -> bool:
    return (
        isinstance(message, HumanMessage)
        and message.additional_kwargs.get("lc_source") == "summarization"
    )


class OperatorMessagesSummarization(SummarizationMiddleware):
    """Summarizes the older part of a conversation, and keeps the operator's own messages
    in it word for word: a model's summary can leave out something the operator said."""

    def __init__(self, model: Any, max_operator_tokens: int, **options: Any) -> None:
        super().__init__(model, **options)
        self._max_operator_tokens = max_operator_tokens

    def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        update = super().before_model(state, runtime)
        return self._with_operator_messages(before=state["messages"], update=update)

    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        update = await super().abefore_model(state, runtime)
        return self._with_operator_messages(before=state["messages"], update=update)

    def _with_operator_messages(
        self, before: list[AnyMessage], update: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if update is None:
            return None
        kept = {message.id for message in update["messages"]}
        said: list[str] = []
        for message in before:
            if message.id in kept or not isinstance(message, HumanMessage):
                continue
            if is_summary(message):
                said += message.additional_kwargs.get(_OPERATOR_MESSAGES, [])
            else:
                said.append(message.text)
        # The newest ones, as many as fit.
        fitting: list[str] = []
        for text in reversed(said):
            size = count_tokens_approximately(
                [HumanMessage(t) for t in [text, *fitting]]
            )
            if size > self._max_operator_tokens:
                break
            fitting.insert(0, text)
        if not fitting:
            return update
        listed = "\n".join(f"{n}. {text}" for n, text in enumerate(fitting, start=1))
        messages = [
            message.model_copy(
                update={
                    "content": f"{message.text}\n\n## THE OPERATOR'S MESSAGES SO FAR, "
                    "WORD FOR WORD\nOldest first. If no newer message follows, the last "
                    f"one is the request to work on now.\n{listed}",
                    "additional_kwargs": {
                        **message.additional_kwargs,
                        _OPERATOR_MESSAGES: fitting,
                    },
                }
            )
            if is_summary(message) and message.id not in {m.id for m in before}
            else message
            for message in update["messages"]
        ]
        return {**update, "messages": messages}
