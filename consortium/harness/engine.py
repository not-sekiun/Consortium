import asyncio
import traceback
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
    ToolErrorMiddleware,
)
from langchain.agents.middleware.human_in_the_loop import Decision as HITLDecision
from langchain.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain.tools import BaseTool, ToolException
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, GraphOutput, Interrupt
from loguru import logger

from consortium.harness.config import HarnessConfig, load_config
from consortium.harness.exceptions import AgentRunError, ModelConfigError
from consortium.harness.load_model import load_model
from consortium.harness.permissions.audit import AuditLog
from consortium.harness.permissions.capability import CapabilityResolver
from consortium.harness.permissions.middleware import (
    AnswerWithoutTools,
    PermissionCheck,
    permission_middleware,
)
from consortium.harness.permissions.policy import (
    Classification,
    Decision,
    Permissions,
    Verdict,
    args_key,
)
from consortium.harness.permissions.review import (
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    Reviewer,
    ReviewItem,
    reject_all,
)
from consortium.harness.permissions.rules import compile_rules
from consortium.harness.permissions.tagging import tool_policy
from consortium.harness.servers import Servers
from consortium.harness.system_prompt import DEFAULT_SYSTEM_PROMPT
from consortium.harness.tools.consortium_tools import build_consortium_tools
from consortium.harness.tools.file_tools import Workspace, build_file_tools
from consortium.harness.tools.shell_tool import ShellJobManager, build_shell_tools


class Engine:
    """Load a model from YAML and create an agent that remembers the conversation.

    Each prompt is sent with the messages of the turns before it, so the agent answers
    in context. The history lives in memory, for as long as the engine does. Its tool
    calls go through the session's permissions: a call that needs approval waits for
    the reviewer given with the prompt.
    """

    def __init__(
        self,
        config_path: str | Path,
        permissions: Permissions | None = None,
        servers: Servers | None = None,
        tools: Sequence[BaseTool] | None = None,
        overrides: dict[str, Any] | None = None,
        *,
        capability_resolver: CapabilityResolver | None = None,
    ) -> None:
        config = load_config(config_path=config_path, overrides=overrides)
        self.model = load_model(config_path=config_path, overrides=overrides)
        self._shell_jobs: ShellJobManager | None = None
        self._capability_resolver: CapabilityResolver | None = (
            capability_resolver
            if capability_resolver is not None
            else (CapabilityResolver(servers=servers) if servers is not None else None)
        )
        if tools is not None:
            self.tools = list(tools)
        else:
            workspace = _workspace(config=config, config_path=Path(config_path))
            if workspace is not None:
                self._shell_jobs = ShellJobManager()
            self.tools = _workspace_tools(
                config=config,
                workspace=workspace,
                classify_read=lambda path: self._check.policy.classify(
                    "read_file", {"path": path}
                ),
                shell_jobs=self._shell_jobs,
            )
            if servers is not None:
                self.tools += build_consortium_tools(
                    servers=servers,
                    workspace=workspace,
                    capability_resolver=self._capability_resolver,
                )
        self.permissions = (
            Permissions(config.permissions.mode) if permissions is None else permissions
        )
        rules = compile_rules(
            config.permissions.rules,
            self.tools,
            capability_resolver=self._capability_resolver,
        )
        self._check = PermissionCheck(
            tool_policy(self.tools, rules),
            self.permissions,
            capability_resolver=self._capability_resolver,
        )
        self.audit = AuditLog(_audit_directory(config))
        # Pausing for a review needs a checkpointer; each turn has its own thread in
        # it, deleted when the turn ends. The conversation is kept in `_history`.
        self._checkpointer = InMemorySaver()
        review, prefetch, gate = permission_middleware(
            self._check, (tool.name for tool in self.tools), self.audit
        )
        middleware: list[AgentMiddleware[Any, Any, Any]] = [
            *_history_middleware(config, self.model),
            # LangChain runs these on the model's answer from the last to the
            # first: the gate gives the calls their ids locally, then the limit
            # can end an oversized turn before capability prefetch or review runs.
            review,
            prefetch,
            # Per thread, since each turn has its own; LangChain's limit per run
            # starts again after every review.
            ToolCallLimitMiddleware(
                thread_limit=config.permissions.max_tool_calls_per_turn,
                exit_behavior="end",
            ),
            gate,
            AnswerWithoutTools(
                check=self._check,
                max_tool_calls=config.permissions.max_tool_calls_per_turn,
                provider=config.llm.provider,
            ),
            ToolErrorMiddleware(_tool_error),
        ]
        self.agent = create_agent(
            model=self.model,
            tools=self.tools,
            system_prompt=config.llm.system_prompt or DEFAULT_SYSTEM_PROMPT,
            middleware=middleware,
            checkpointer=self._checkpointer,
        )
        self._history: list[AnyMessage] = []
        # Whether the last turn replaced older messages with a summary.
        self.summarized = False

    @property
    def history(self) -> list[AnyMessage]:
        """The messages of the turns kept so far, oldest first."""
        return list(self._history)

    @property
    def shell_jobs(self) -> ShellJobManager | None:
        """Background shell jobs tracked by this engine, or None without a workspace."""
        return self._shell_jobs

    def run(self, prompt: str = "Say hello world.") -> str:
        """Send one prompt without the UI: calls that need approval are rejected."""
        return asyncio.run(self.arun(prompt, reviewer=reject_all))

    async def arun(self, prompt: str, reviewer: Reviewer) -> str:
        """Send a prompt, after the conversation so far, and return the reply's text.

        A turn that fails or is cancelled is remembered up to its last tool call, so
        that the model does not repeat what it did. One without a call is forgotten.
        """
        thread_id = uuid4().hex
        config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        self._check.forget()
        request: Any = {"messages": [*self._history, HumanMessage(content=prompt)]}
        try:
            while True:
                output = await self._invoke(request, config)
                if not output.interrupts:
                    break
                (interrupt,) = output.interrupts
                call_ids = await self._reviewed_call_ids(config)
                decisions = await self._review(interrupt, reviewer, call_ids)
                request = Command(resume={"decisions": decisions})
        except BaseException:
            await self._remember_unfinished_turn(config)
            raise
        finally:
            self._checkpointer.delete_thread(thread_id)
        self._remember(output.value["messages"])
        return self._history[-1].text

    def _remember(self, messages: Sequence[AnyMessage]) -> None:
        earlier = {message.id for message in self._history}
        self._history = list(messages)
        self.summarized = any(
            _is_summary(message) and message.id not in earlier
            for message in self._history
        )

    async def _remember_unfinished_turn(self, config: RunnableConfig) -> None:
        state = await self.agent.aget_state(config)
        messages: list[AnyMessage] = list(state.values.get("messages", []))
        # The calls of the model's last message are reviewed before any of them runs.
        if state.interrupts:
            messages.pop()
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        # Providers refuse a call without a result.
        messages += [
            ToolMessage(
                content="The turn ended before this call returned. It may have run, in "
                "part or in full.",
                name=tool_call["name"],
                tool_call_id=tool_call["id"],
                status="error",
                id=uuid4().hex,
            )
            for message in messages
            if isinstance(message, AIMessage)
            for tool_call in message.tool_calls
            if tool_call["id"] not in answered
        ]
        earlier = {message.id for message in self._history}
        if any(isinstance(m, ToolMessage) and m.id not in earlier for m in messages):
            self._remember(messages)

    def reset(self) -> None:
        """Forget the conversation: the next prompt starts a new one."""
        self._history = []
        self.summarized = False

    async def close(self) -> None:
        """Stop any running background shell jobs owned by this engine."""
        if self._shell_jobs is not None:
            await self._shell_jobs.close()

    async def _invoke(self, request: Any, config: RunnableConfig) -> GraphOutput:
        try:
            return await self.agent.ainvoke(request, config, version="v2")
        except Exception as exc:
            # Provider exceptions can contain API keys or other config values, so only
            # the type and place of the error are shown and logged.
            name = type(exc).__name__
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int):
                name += f" (HTTP {status_code})"
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            logger.error(
                "Agent run failed: {} at {}:{}", name, frame.filename, frame.lineno
            )
            raise AgentRunError(
                f"Agent run failed: {name}. If it comes from the model provider, check "
                "the model name, credentials, and backend connection. For Ollama, ensure "
                "the server is running and the model is installed."
            ) from exc

    async def _reviewed_call_ids(self, config: RunnableConfig) -> list[str | None]:
        """The ids of the calls waiting for review, in the order they are reviewed.

        The review lists calls without their ids; they are the calls in the model's
        last message that were asked about, in order, as LangChain picks them: it
        only asks about the calls to tools it has.
        """
        names = {tool.name for tool in self.tools}
        state = await self.agent.aget_state(config)
        message = next(
            (m for m in reversed(state.values["messages"]) if isinstance(m, AIMessage)),
            None,
        )
        if message is None:
            return []
        return [
            tool_call.get("id")
            for tool_call in message.tool_calls
            if tool_call["name"] in names
            and self._check.verdict_for(tool_call).decision is Decision.ASK
        ]

    async def _review(
        self,
        interrupt: Interrupt,
        reviewer: Reviewer,
        call_ids: Sequence[str | None] = (),
    ) -> list[HITLDecision]:
        decisions: list[HITLDecision] = []
        approved_for_session: list[tuple[ReviewItem, str]] = []
        actions = interrupt.value["action_requests"]
        if len(call_ids) != len(actions):
            call_ids = [None] * len(actions)
        for action, call_id in zip(actions, call_ids, strict=True):
            name, args = action["name"], action["args"]
            await self._check.prepare(name, args)
            reviewed_context = self._check.approval_context(name, args)
            recheck_contexts: dict[str, str] = {}

            def _recheck(
                edited: Mapping[str, Any],
                name: str = name,
                contexts: dict[str, str] = recheck_contexts,
            ) -> Verdict:
                contexts[args_key(edited)] = self._check.approval_context(name, edited)
                return self._check.check(name, edited)

            item = ReviewItem(
                tool=name,
                args=args,
                classification=self._check.policy.classify(name, args),
                recheck=_recheck,
                prepare=lambda edited, name=name: self._check.prepare(
                    name, edited, force_refresh=True
                ),
            )
            decision = await reviewer(item)
            if isinstance(decision, Approve) and decision.for_session:
                approved_for_session.append((item, reviewed_context))
            elif isinstance(decision, Edit):
                edited_context = recheck_contexts.get(
                    args_key(decision.args),
                    self._check.approval_context(name, decision.args),
                )
                self._check.record_reviewed_edit(call_id, decision.args, edited_context)
            elif isinstance(decision, Reject):
                self._check.record_declined(tool=name, args=args)
            self._record_review(call_id, item, decision)
            decisions.append(self._decision(item, decision))
        # Only once every call is reviewed: a review cancelled partway through must
        # not leave approvals behind for later turns.
        for item, reviewed_context in approved_for_session:
            self.permissions.approve_for_session(
                item.tool,
                item.args,
                context_key=reviewed_context,
            )
        return decisions

    def _record_review(
        self, call_id: str | None, item: ReviewItem, decision: ReviewDecision
    ) -> None:
        match decision:
            case Approve(for_session=True):
                answer, edited, message = "approve_for_session", None, ""
            case Approve():
                answer, edited, message = "approve", None, ""
            case Edit(args=args):
                answer, edited, message = "edit", args, ""
            case Reject(reason=reason):
                answer, edited, message = "reject", None, reason
        self.audit.review(
            call_id=call_id,
            tool=item.tool,
            args=item.args,
            classification=item.classification,
            answer=answer,
            edited_args=edited,
            message=message,
        )

    def _decision(self, item: ReviewItem, decision: ReviewDecision) -> HITLDecision:
        match decision:
            case Approve():
                return {"type": "approve"}
            case Edit(args=args):
                return {
                    "type": "edit",
                    "edited_action": {"name": item.tool, "args": args},
                }
            case Reject(reason=reason):
                because = f" The reason given: {reason}" if reason else ""
                return {
                    "type": "reject",
                    "message": "This call was declined. It was not run, and nothing was "
                    f"changed.{because} Do not make it again. Tell the operator that it "
                    "was not done because it was declined.",
                }


def _history_middleware(
    config: HarnessConfig, model: Any
) -> list[AgentMiddleware[Any, Any, Any]]:
    """Summarizes the older part of a long conversation, keeping tool calls with their
    results, so it stays within the model's context."""
    limit = config.history.summarize_at_tokens
    if limit is None:
        return []
    return [
        SummarizationMiddleware(
            model,
            trigger=("tokens", limit),
            keep=("tokens", config.history.keep_tokens),
            # Not trimmed: trimming cuts from the start, where the earlier summary
            # is, and a large tool result can push the rest past any fixed budget.
            # What is summarized is never more than the model is about to be sent.
            trim_tokens_to_summarize=None,
        )
    ]


def _workspace(config: HarnessConfig, config_path: Path) -> Workspace | None:
    if config.workspace is None:
        return None
    root = Path(config.workspace.root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ModelConfigError(f"Cannot use '{root}' as the workspace: {exc}") from exc
    # The agent must not loosen its own permissions, read the server password in the
    # config, or rewrite the record of what it did.
    protected = [config_path]
    audit_directory = _audit_directory(config)
    if audit_directory is not None:
        protected.append(audit_directory)
    return Workspace(root=root, protected=protected)


def _workspace_tools(
    config: HarnessConfig,
    workspace: Workspace | None,
    classify_read: Callable[[str], Classification],
    shell_jobs: ShellJobManager | None = None,
) -> list[BaseTool]:
    if workspace is None:
        return []
    assert config.workspace is not None
    return [
        *build_file_tools(workspace=workspace, classify_read=classify_read),
        *build_shell_tools(
            root=workspace.root,
            timeout_seconds=config.workspace.command_timeout_seconds,
            jobs=shell_jobs,
        ),
    ]


def _tool_error(error: Exception, request: ToolCallRequest) -> str | None:
    """What the model is told when a tool fails, so it can try something else. Any
    other error is a bug, and ends the turn."""
    return str(error) if isinstance(error, ToolException | OSError) else None


def _is_summary(message: BaseMessage) -> bool:
    return (
        isinstance(message, HumanMessage)
        and message.additional_kwargs.get("lc_source") == "summarization"
    )


def _audit_directory(config: HarnessConfig) -> Path | None:
    if config.permissions.audit_log is None:
        return None
    return Path(config.permissions.audit_log)
