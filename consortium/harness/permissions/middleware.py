"""Enforce the permission policy in the agent graph.

LangChain's `HumanInTheLoopMiddleware` pauses the run for every call whose verdict is
"ask", with one interrupt per model turn. A gate inside it then checks each call as it
is about to run, the reviewer's edit included, and refuses forbidden ones: the model
gets the reason in place of the tool's result.
"""

import threading
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from uuid import uuid4

from langchain.agents.middleware import (
    AgentMiddleware,
    HumanInTheLoopMiddleware,
    InterruptOnConfig,
    ToolCallRequest,
)
from langchain.messages import AIMessage, ToolCall, ToolMessage
from langgraph.types import Command

from consortium.harness.permissions.policy import (
    Decision,
    Permissions,
    ToolPolicy,
    Verdict,
    args_key,
)

type ToolCallHandler = Callable[[ToolCallRequest], ToolMessage | Command[Any]]
type AsyncToolCallHandler = Callable[
    [ToolCallRequest], Awaitable[ToolMessage | Command[Any]]
]


class PermissionCheck:
    """The verdicts for one agent's tool calls, from its policy and the session's
    permissions."""

    def __init__(self, policy: ToolPolicy, permissions: Permissions) -> None:
        self.policy = policy
        self.permissions = permissions
        self._lock = threading.Lock()
        self._asked: dict[tuple[str | None, str, str], Verdict] = {}

    def check(self, tool: str, args: Mapping[str, Any]) -> Verdict:
        """The verdict now, for this call."""
        return self.permissions.verdict(tool, args, self.policy.classify(tool, args))

    def verdict_for(self, tool_call: ToolCall) -> Verdict:
        """The verdict for a call the model made, the same each time it is asked.

        LangChain decides again whether to pause for a call when the run resumes, and
        the answer must not change in between, or the reviewer's decisions no longer
        line up with the calls. Approving a call for the session would change it.
        """
        key = (tool_call.get("id"), tool_call["name"], args_key(tool_call["args"]))
        with self._lock:
            verdict = self._asked.get(key)
            if verdict is None:
                verdict = self._asked[key] = self.check(
                    tool_call["name"], tool_call["args"]
                )
            return verdict

    def forget(self) -> None:
        """Start a new turn: verdicts given to earlier calls are not kept."""
        with self._lock:
            self._asked.clear()


class PermissionGate(AgentMiddleware):
    """Refuses a forbidden call as it is about to run, after any reviewer edit.

    It also gives every tool call the model made a unique id before the review sees
    them. LangChain matches a reviewer's edit and a rejection's message to their call
    by id, so a missing or repeated id would let an edited call run unedited, run an
    edit twice, or leave a call without a result.
    """

    def __init__(self, check: PermissionCheck) -> None:
        super().__init__()
        self._check = check

    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        # `create_agent` runs `after_model` hooks in reverse order, so this runs
        # before the review that comes ahead of it in `permission_middleware`.
        message = next(
            (m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None
        )
        if message is None or not message.tool_calls:
            return None
        seen: set[str] = set()
        tool_calls: list[ToolCall] = []
        for tool_call in message.tool_calls:
            call_id = tool_call.get("id")
            if not call_id or call_id in seen:
                tool_call = {**tool_call, "id": f"call_{uuid4().hex}"}
            seen.add(tool_call["id"])
            tool_calls.append(tool_call)
        if tool_calls == message.tool_calls:
            return None
        # The same message id, so the state replaces the message rather than adding it.
        return {"messages": [message.model_copy(update={"tool_calls": tool_calls})]}

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: ToolCallHandler
    ) -> ToolMessage | Command[Any]:
        refusal = self._refusal(request.tool_call)
        return refusal if refusal is not None else handler(request)

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: AsyncToolCallHandler
    ) -> ToolMessage | Command[Any]:
        refusal = self._refusal(request.tool_call)
        return refusal if refusal is not None else await handler(request)

    def _refusal(self, tool_call: ToolCall) -> ToolMessage | None:
        verdict = self._check.check(tool_call["name"], tool_call["args"])
        if verdict.decision is not Decision.DENY:
            return None
        return ToolMessage(
            content=(
                "The harness permission policy refused this call: "
                f"{verdict.classification.reason} The tool was not run. Do not retry "
                "this call."
            ),
            name=tool_call["name"],
            tool_call_id=tool_call["id"],
            status="error",
        )


def permission_middleware(
    check: PermissionCheck, tool_names: Iterable[str]
) -> list[AgentMiddleware]:
    """The middleware to give `create_agent`, in this order: review, then the gate."""

    def needs_review(request: ToolCallRequest) -> bool:
        return check.verdict_for(request.tool_call).decision is Decision.ASK

    def description(tool_call: ToolCall, state: Any, runtime: Any) -> str:
        return check.verdict_for(tool_call).classification.reason

    review = HumanInTheLoopMiddleware(
        interrupt_on={
            name: InterruptOnConfig(
                allowed_decisions=["approve", "edit", "reject"],
                when=needs_review,
                description=description,
            )
            for name in tool_names
        }
    )
    return [review, PermissionGate(check)]
