import itertools
from typing import Any

from langchain.messages import AIMessage
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from pydantic import Field

from consortium.harness.config import HarnessConfig

_call_ids = itertools.count(1)


class ScriptedModel(GenericFakeChatModel):
    """A chat model that answers with the given messages, tool calls included, and
    records the messages each answer was asked for."""

    prompts: list[list[BaseMessage]] = Field(default_factory=list)

    @classmethod
    def replying(cls, *replies: str | AIMessage) -> ScriptedModel:
        messages = [
            AIMessage(content=reply) if isinstance(reply, str) else reply
            for reply in replies
        ]
        return cls(messages=iter(messages))

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        return self

    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        self.prompts.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def harness_config(
    *, history: dict[str, Any] | None = None, **permissions: Any
) -> HarnessConfig:
    """A valid harness config, with these settings in its `permissions:` block and,
    if given, its `history:` block."""
    # No audit log unless a test asks for one: it would be written to the disk.
    return HarnessConfig.model_validate(
        {
            "llm": {"provider": "ollama", "model": "fake"},
            "permissions": {"audit_log": None, **permissions},
            "history": history or {},
        }
    )


def tool_calls(*calls: tuple[str, dict[str, Any]]) -> AIMessage:
    """A model turn that makes these tool calls, each with a new ID."""
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": f"call-{next(_call_ids)}"}
            for name, args in calls
        ],
    )


def tool_call(name: str, args: dict[str, Any]) -> AIMessage:
    return tool_calls((name, args))
