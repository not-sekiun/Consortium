"""Enforce the permission policy in the agent graph.

LangChain's `HumanInTheLoopMiddleware` pauses the run for every call whose verdict is
"ask", with one interrupt per model turn. A gate inside it then checks each call as it
is about to run, the reviewer's edit included, and refuses forbidden ones: the model
gets the reason in place of the tool's result.
"""

import asyncio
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

from consortium.harness.permissions.audit import AuditLog
from consortium.harness.permissions.capability import (
    CAPABILITY_METADATA_TOOLS,
    CapabilityResolver,
)
from consortium.harness.permissions.policy import (
    Decision,
    Permissions,
    ToolPolicy,
    Verdict,
    args_key,
    decide,
)

type ToolCallHandler = Callable[[ToolCallRequest], ToolMessage | Command[Any]]
type AsyncToolCallHandler = Callable[
    [ToolCallRequest], Awaitable[ToolMessage | Command[Any]]
]


class PermissionCheck:
    """The verdicts for one agent's tool calls, from its policy and the session's
    permissions."""

    def __init__(
        self,
        policy: ToolPolicy,
        permissions: Permissions,
        *,
        capability_resolver: CapabilityResolver | None = None,
    ) -> None:
        self.policy = policy
        self.permissions = permissions
        self._capability_resolver = capability_resolver
        self._lock = threading.Lock()
        self._asked: dict[tuple[str | None, str, str], Verdict] = {}
        # The first verdict each call id got, and the arguments it had then.
        self._first: dict[str, tuple[str, Verdict]] = {}

    async def prepare(self, tool: str, args: Mapping[str, Any]) -> None:
        """Prefetch any server-side metadata needed to classify this tool call."""
        if self._capability_resolver is None or tool not in CAPABILITY_METADATA_TOOLS:
            return
        server = args.get("server")
        agent_id = args.get("agent_id")
        command = args.get("command")
        if (
            isinstance(server, str)
            and server
            and isinstance(agent_id, str)
            and isinstance(command, str)
            and command.strip()
        ):
            await self._capability_resolver.resolve(server, agent_id, command)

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
                call_id = tool_call.get("id")
                if call_id:
                    self._first.setdefault(call_id, (key[2], verdict))
            return verdict

    def first_verdict(self, call_id: str | None) -> tuple[str, Verdict] | None:
        """The arguments (as `args_key`) and verdict a call had when the model made
        it, if this turn has seen it."""
        if not call_id:
            return None
        with self._lock:
            return self._first.get(call_id)

    def forget(self) -> None:
        """Start a new turn: verdicts given to earlier calls are not kept."""
        with self._lock:
            self._asked.clear()
            self._first.clear()


class PermissionGate(AgentMiddleware):
    """Refuses a forbidden call as it is about to run, after any reviewer edit.

    It also gives every tool call the model made a unique id before the review sees
    them. LangChain matches a reviewer's edit and a rejection's message to their call
    by id, so a missing or repeated id would let an edited call run unedited, run an
    edit twice, or leave a call without a result.
    """

    def __init__(self, check: PermissionCheck, audit: AuditLog | None = None) -> None:
        super().__init__()
        self._check = check
        self._audit = AuditLog(None) if audit is None else audit
        # Every call id given out, with the id of the message that holds it. Earlier
        # messages can be summarized away, so the state alone cannot show which ids
        # were used.
        self._owners: dict[str, str | None] = {}

    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        # `create_agent` runs `after_model` hooks in reverse order, so this runs
        # before the review that comes ahead of it in `permission_middleware`.
        message = next(
            (m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None
        )
        if message is None or not message.tool_calls:
            return None
        # Unique across the session, not just this message: the audit log and the
        # per-turn verdicts tell calls apart by id.
        seen = {
            tool_call.get("id") or ""
            for earlier in state["messages"]
            if isinstance(earlier, AIMessage) and earlier is not message
            for tool_call in earlier.tool_calls
        }
        tool_calls: list[ToolCall] = []
        for tool_call in message.tool_calls:
            call_id = tool_call.get("id")
            if (
                not call_id
                or call_id in seen
                or self._owners.get(call_id, message.id) != message.id
            ):
                tool_call = {**tool_call, "id": f"call_{uuid4().hex}"}
            seen.add(tool_call["id"])
            self._owners[tool_call["id"]] = message.id
            tool_calls.append(tool_call)
        if tool_calls == message.tool_calls:
            return None
        # The same message id, so the state replaces the message rather than adding it.
        return {"messages": [message.model_copy(update={"tool_calls": tool_calls})]}

    async def aafter_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        update = self.after_model(state, runtime)
        messages = update["messages"] if update is not None else state["messages"]
        message = next(
            (m for m in reversed(messages) if isinstance(m, AIMessage)), None
        )
        if message is not None and message.tool_calls:
            seen_targets: set[tuple[str, str, str]] = set()
            prepares: list[Awaitable[None]] = []
            for tool_call in message.tool_calls:
                name = tool_call["name"]
                args = tool_call["args"]
                server = args.get("server")
                agent_id = args.get("agent_id")
                if isinstance(server, str) and isinstance(agent_id, str):
                    target_key = (name, server, agent_id)
                    if target_key in seen_targets:
                        continue
                    seen_targets.add(target_key)
                prepares.append(self._check.prepare(name, args))
            if prepares:
                await asyncio.gather(*prepares)
        return update

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: ToolCallHandler
    ) -> ToolMessage | Command[Any]:
        refusal = self._refusal(request.tool_call)
        return refusal if refusal is not None else handler(request)

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: AsyncToolCallHandler
    ) -> ToolMessage | Command[Any]:
        await self._check.prepare(request.tool_call["name"], request.tool_call["args"])
        refusal = self._refusal(request.tool_call)
        return refusal if refusal is not None else await handler(request)

    def _refusal(self, tool_call: ToolCall) -> ToolMessage | None:
        verdict = self._check.check(tool_call["name"], tool_call["args"])
        # Something else in the same turn can make a call riskier after it was let
        # through without a review.
        first = self._check.first_verdict(tool_call.get("id"))
        unreviewed = (
            verdict.decision is Decision.ASK
            and first is not None
            and first[1].decision is Decision.ALLOW
        )
        refused = unreviewed or verdict.decision is Decision.DENY
        logged = self._record(tool_call=tool_call, verdict=verdict, refused=refused)
        if unreviewed:
            return _refused(
                tool_call,
                "This call needs approval now, though it did not when you made it: "
                f"{verdict.classification.reason} The tool was not run. Make the call "
                "again to have it reviewed.",
            )
        if verdict.decision is Decision.DENY:
            return _refused(
                tool_call,
                "The harness permission policy refused this call: "
                f"{verdict.classification.reason} The tool was not run. Do not retry "
                "this call.",
            )
        # No call runs without a record of it.
        if not logged:
            return _refused(
                tool_call,
                "The harness could not write this call to its permission audit log, "
                "so the tool was not run.",
            )
        return None

    def _record(self, tool_call: ToolCall, verdict: Verdict, refused: bool) -> bool:
        """Write the call to the audit log, with what let it run or refused it."""
        first = self._check.first_verdict(tool_call.get("id"))
        reviewed = first is not None and first[1].decision is Decision.ASK
        permissions = self._check.permissions
        risk = verdict.classification.risk
        if refused:
            decided_by = "policy"
        elif reviewed:
            decided_by = "reviewer"
        elif verdict.approved_for_session:
            decided_by = "session_approval"
        elif (
            permissions.bypass
            and decide(risk, permissions.mode, bypass=False) is not Decision.ALLOW
        ):
            decided_by = "bypass_flag"
        else:
            decided_by = "policy"
        return self._audit.call(
            call_id=tool_call.get("id"),
            tool=tool_call["name"],
            args=tool_call["args"],
            classification=verdict.classification,
            permissions=permissions,
            outcome="refused" if refused else "allowed",
            decided_by=decided_by,
            edited=first is not None and first[0] != args_key(tool_call["args"]),
        )


def _refused(tool_call: ToolCall, reason: str) -> ToolMessage:
    return ToolMessage(
        content=reason,
        name=tool_call["name"],
        tool_call_id=tool_call["id"],
        status="error",
    )


def permission_middleware(
    check: PermissionCheck, tool_names: Iterable[str], audit: AuditLog | None = None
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
    return [review, PermissionGate(check, audit)]
