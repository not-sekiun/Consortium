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
    ModelRequest,
    ModelResponse,
    ToolCallRequest,
)
from langchain.messages import AIMessage, HumanMessage, ToolCall, ToolMessage
from langgraph.types import Command

from consortium.harness.permissions.audit import AuditLog
from consortium.harness.permissions.capability import (
    CAPABILITY_METADATA_TOOLS,
    CapabilityResolver,
)
from consortium.harness.permissions.policy import (
    Classification,
    Decision,
    Permissions,
    Risk,
    ToolPolicy,
    Verdict,
    args_key,
    decide,
)

type ToolCallHandler = Callable[[ToolCallRequest], ToolMessage | Command[Any]]
type AsyncToolCallHandler = Callable[
    [ToolCallRequest], Awaitable[ToolMessage | Command[Any]]
]


_MAX_CONCURRENT_PREFETCH = 4

_DECLINED_EARLIER = Verdict(
    Classification(
        Risk.FORBIDDEN,
        "This call was already declined in this turn, so nothing was changed.",
    ),
    Decision.DENY,
)


def _capability_target(
    tool: str, args: Mapping[str, Any]
) -> tuple[str, str, str] | None:
    """Return validated `(server, agent_id, command)` for capability-aware tools."""
    if tool not in CAPABILITY_METADATA_TOOLS:
        return None
    server = args.get("server")
    agent_id = args.get("agent_id")
    command = args.get("command")
    if (
        isinstance(server, str)
        and server
        and isinstance(agent_id, str)
        and agent_id
        and isinstance(command, str)
        and command.strip()
    ):
        return server, agent_id, command
    return None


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
        # The first verdict each call id got, the arguments it had then, and its
        # approval context fingerprint (server session + capability metadata).
        self._first: dict[str, tuple[str, Verdict, str]] = {}
        # Reviewed edit snapshots keyed by call_id: `(edited_args_key, context_key)`.
        self._reviewed_edits: dict[str, tuple[str, str]] = {}
        # The calls declined at the review in this turn, as `(tool, args_key)`.
        self._declined: set[tuple[str, str]] = set()
        # Whether the model made one of them again.
        self.repeated_declined = False

    async def prepare(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        force_refresh: bool = False,
    ) -> None:
        """Prefetch any server-side metadata needed to classify this tool call."""
        if self._capability_resolver is None:
            return
        target = _capability_target(tool, args)
        if target is None:
            return
        server, agent_id, command = target
        await self._capability_resolver.resolve(
            server, agent_id, command, force_refresh=force_refresh
        )

    def approval_context(self, tool: str, args: Mapping[str, Any]) -> str:
        """Context key binding session approvals and review snapshots to metadata."""
        if self._capability_resolver is None:
            return ""
        target = _capability_target(tool, args)
        if target is None:
            return ""
        server, agent_id, command = target
        return self._capability_resolver.approval_context(server, agent_id, command)

    def check(self, tool: str, args: Mapping[str, Any]) -> Verdict:
        """The verdict now, for this call."""
        return self.permissions.verdict(
            tool,
            args,
            self.policy.classify(tool, args),
            context_key=self.approval_context(tool, args),
        )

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
                verdict = self._asked[key] = (
                    _DECLINED_EARLIER
                    if (key[1], key[2]) in self._declined
                    else self.check(tool_call["name"], tool_call["args"])
                )
                call_id = tool_call.get("id")
                if call_id:
                    context = self.approval_context(
                        tool_call["name"], tool_call["args"]
                    )
                    self._first.setdefault(call_id, (key[2], verdict, context))
            return verdict

    def first_verdict(self, call_id: str | None) -> tuple[str, Verdict] | None:
        """The arguments (as `args_key`) and verdict a call had when the model made
        it, if this turn has seen it."""
        if not call_id:
            return None
        with self._lock:
            entry = self._first.get(call_id)
            return None if entry is None else (entry[0], entry[1])

    def first_context(self, call_id: str | None) -> str | None:
        """The approval context fingerprint recorded when the model made the call."""
        if not call_id:
            return None
        with self._lock:
            entry = self._first.get(call_id)
            return None if entry is None else entry[2]

    def record_reviewed_edit(
        self, call_id: str | None, edited_args: Mapping[str, Any], context_key: str
    ) -> None:
        """Record the approval context observed when a reviewer edited `call_id`."""
        if not call_id:
            return
        with self._lock:
            self._reviewed_edits[call_id] = (args_key(edited_args), context_key)

    def record_declined(self, tool: str, args: Mapping[str, Any]) -> None:
        """Refuse this exact call when the model makes it again in this turn."""
        with self._lock:
            self._declined.add((tool, args_key(args)))

    def reviewed_context(
        self, call_id: str | None, current_args_key: str
    ) -> str | None:
        """The approval context observed when this call (or its edit) was reviewed."""
        if not call_id:
            return None
        with self._lock:
            edited = self._reviewed_edits.get(call_id)
            if edited is not None and edited[0] == current_args_key:
                return edited[1]
            entry = self._first.get(call_id)
            if entry is not None and entry[0] == current_args_key:
                return entry[2]
            return None

    def forget(self) -> None:
        """Start a new turn: verdicts given to earlier calls are not kept."""
        with self._lock:
            self._asked.clear()
            self._first.clear()
            self._reviewed_edits.clear()
            self._declined.clear()
            self.repeated_declined = False


class CapabilityPrefetchMiddleware(AgentMiddleware):
    """Prefetches capability metadata after per-turn tool-call limits pass.

    Placed between `HumanInTheLoopMiddleware` and `ToolCallLimitMiddleware` so turns
    ended by the tool-call limit never trigger network fetches, and pending
    `task_agent` calls are deduplicated and bounded before review classification.
    """

    def __init__(self, check: PermissionCheck) -> None:
        super().__init__()
        self._check = check

    async def aafter_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        messages = state["messages"]
        if not messages or not isinstance(messages[-1], AIMessage):
            return None
        message = messages[-1]
        if not message.tool_calls:
            return None
        seen_agents: set[tuple[str, str]] = set()
        targets: list[tuple[str, Mapping[str, Any]]] = []
        for tool_call in message.tool_calls:
            name = tool_call["name"]
            args = tool_call["args"]
            target = _capability_target(name, args)
            if target is None:
                continue
            server, agent_id, _ = target
            agent_key = (server, agent_id)
            if agent_key in seen_agents:
                continue
            seen_agents.add(agent_key)
            targets.append((name, args))
        if not targets:
            return None
        semaphore = asyncio.Semaphore(_MAX_CONCURRENT_PREFETCH)

        async def _bounded_prepare(name: str, args: Mapping[str, Any]) -> None:
            async with semaphore:
                await self._check.prepare(name, args)

        await asyncio.gather(*(_bounded_prepare(name, args) for name, args in targets))
        return None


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

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: ToolCallHandler
    ) -> ToolMessage | Command[Any]:
        refusal = self._refusal(request.tool_call)
        return refusal if refusal is not None else handler(request)

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: AsyncToolCallHandler
    ) -> ToolMessage | Command[Any]:
        await self._check.prepare(
            request.tool_call["name"],
            request.tool_call["args"],
            force_refresh=True,
        )
        refusal = self._refusal(request.tool_call)
        return refusal if refusal is not None else await handler(request)

    def _refusal(self, tool_call: ToolCall) -> ToolMessage | None:
        # Asked first, as the same call can have been declined before this one.
        verdict = self._check.verdict_for(tool_call)
        if verdict is _DECLINED_EARLIER:
            self._check.repeated_declined = True
        else:
            verdict = self._check.check(tool_call["name"], tool_call["args"])
        # Something else in the same turn can make a call riskier after it was let
        # through without a review, or server-side capability metadata can change
        # between review and execution.
        call_id = tool_call.get("id")
        first = self._check.first_verdict(call_id)
        current_args = args_key(tool_call["args"])
        reviewed_context = self._check.reviewed_context(call_id, current_args)
        current_context = self._check.approval_context(
            tool_call["name"], tool_call["args"]
        )
        unreviewed = (
            verdict.decision is Decision.ASK
            and first is not None
            and first[1].decision is Decision.ALLOW
        )
        stale_review = (
            verdict.decision is Decision.ASK
            and first is not None
            and first[1].decision is Decision.ASK
            and reviewed_context is not None
            and current_context != reviewed_context
        )
        refused = unreviewed or stale_review or verdict.decision is Decision.DENY
        logged = self._record(tool_call=tool_call, verdict=verdict, refused=refused)
        if unreviewed:
            return _refused(
                tool_call,
                "This call needs approval now, though it did not when you made it: "
                f"{verdict.classification.reason} The tool was not run. Make the call "
                "again to have it reviewed.",
            )
        if stale_review:
            return _refused(
                tool_call,
                "The target capability's metadata changed after this call was "
                f"reviewed: {verdict.classification.reason} The tool was not run. "
                "Make the call again to have it reviewed.",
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


class AnswerWithoutTools(AgentMiddleware[Any, Any, Any]):
    """Make a model that is stuck answer the operator instead of calling more tools.

    That is a model that repeats a call that was declined, or that has used up the tool
    calls of its turn.
    """

    def __init__(
        self, check: PermissionCheck, max_tool_calls: int, provider: str
    ) -> None:
        super().__init__()
        self._check = check
        self._max_tool_calls = max_tool_calls
        self._provider = provider

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        return handler(self._limited(request=request))

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        return await handler(self._limited(request=request))

    def _limited(self, request: ModelRequest[Any]) -> ModelRequest[Any]:
        counts = request.state.get("thread_tool_call_count", {})
        if self._check.repeated_declined:
            why = "You repeated a call that was declined."
        elif counts.get("__all__", 0) >= self._max_tool_calls:
            why = "You have used all the tool calls that one request may make."
        else:
            return request
        # Only this model call sees the notice; the conversation does not keep it.
        notice = HumanMessage(
            f"[Notice from the harness, not from the operator] {why} You cannot call any "
            "more tools for this request. Answer the operator's request now from what "
            "you have found out. Say plainly what was not done or not found, and do not "
            "guess."
        )
        messages = [*request.messages, notice]
        # Anthropic refuses a conversation with tool calls in it if no tools are given.
        # Ollama ignores `tool_choice`, so there the tools have to go.
        if self._provider == "anthropic":
            return request.override(messages=messages, tool_choice={"type": "none"})
        return request.override(messages=messages, tools=[])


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
    """The middleware to give `create_agent`: review, capability prefetch, then gate."""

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
    return [review, CapabilityPrefetchMiddleware(check), PermissionGate(check, audit)]
