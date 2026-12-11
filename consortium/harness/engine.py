import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware.human_in_the_loop import Decision as HITLDecision
from langchain.messages import AnyMessage, HumanMessage
from langchain.tools import BaseTool
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, GraphOutput, Interrupt

from consortium.harness.config import load_config
from consortium.harness.exceptions import AgentRunError
from consortium.harness.load_model import load_model
from consortium.harness.permissions.middleware import (
    PermissionCheck,
    permission_middleware,
)
from consortium.harness.permissions.policy import Permissions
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
from consortium.harness.simulated_tools import simulated_tools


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
        *,
        tools: Sequence[BaseTool] | None = None,
    ) -> None:
        config = load_config(config_path)
        self.model = load_model(config_path=config_path)
        # Simulated until the harness has real tools.
        self.tools = list(simulated_tools() if tools is None else tools)
        self.permissions = (
            Permissions(config.permissions.mode) if permissions is None else permissions
        )
        rules = compile_rules(config.permissions.rules, self.tools)
        self._check = PermissionCheck(tool_policy(self.tools, rules), self.permissions)
        # Pausing for a review needs a checkpointer; each turn has its own thread in
        # it, deleted when the turn ends. The conversation is kept in `_history`.
        self._checkpointer = InMemorySaver()
        self.agent = create_agent(
            model=self.model,
            tools=self.tools,
            middleware=permission_middleware(
                self._check, (tool.name for tool in self.tools)
            ),
            checkpointer=self._checkpointer,
        )
        self._history: list[AnyMessage] = []

    @property
    def history(self) -> list[AnyMessage]:
        """The messages of the turns kept so far, oldest first."""
        return list(self._history)

    def run(self, prompt: str = "Say hello world.") -> str:
        """Send one prompt without the UI: calls that need approval are rejected."""
        return asyncio.run(self.arun(prompt, reviewer=reject_all))

    async def arun(self, prompt: str, reviewer: Reviewer) -> str:
        """Send a prompt, after the conversation so far, and return the reply's text.

        A turn that fails or is cancelled is not remembered.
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
                decisions = await self._review(interrupt, reviewer)
                request = Command(resume={"decisions": decisions})
        finally:
            self._checkpointer.delete_thread(thread_id)
        self._history = list(output.value["messages"])
        return self._history[-1].text

    def reset(self) -> None:
        """Forget the conversation: the next prompt starts a new one."""
        self._history = []

    async def _invoke(self, request: Any, config: RunnableConfig) -> GraphOutput:
        try:
            return await self.agent.ainvoke(request, config, version="v2")
        except Exception as exc:
            # Provider exceptions can contain API keys or other config values.
            raise AgentRunError(
                "Agent run failed. Check the model name, credentials, and backend "
                "connection. For Ollama, ensure the server is running and the "
                "model is installed."
            ) from exc

    async def _review(
        self, interrupt: Interrupt, reviewer: Reviewer
    ) -> list[HITLDecision]:
        decisions: list[HITLDecision] = []
        approved_for_session: list[ReviewItem] = []
        for action in interrupt.value["action_requests"]:
            name, args = action["name"], action["args"]
            item = ReviewItem(
                tool=name,
                args=args,
                classification=self._check.policy.classify(name, args),
                recheck=lambda edited, name=name: self._check.check(name, edited),
            )
            decision = await reviewer(item)
            if isinstance(decision, Approve) and decision.for_session:
                approved_for_session.append(item)
            decisions.append(self._decision(item, decision))
        # Only once every call is reviewed: a review cancelled partway through must
        # not leave approvals behind for later turns.
        for item in approved_for_session:
            self.permissions.approve_for_session(item.tool, item.args)
        return decisions

    def _decision(self, item: ReviewItem, decision: ReviewDecision) -> HITLDecision:
        match decision:
            case Approve():
                return {"type": "approve"}
            case Edit(args=args):
                return {
                    "type": "edit",
                    "edited_action": {"name": item.tool, "args": args},
                }
            case Reject(reason=reason) if reason:
                return {"type": "reject", "message": reason}
            case _:
                return {"type": "reject"}
