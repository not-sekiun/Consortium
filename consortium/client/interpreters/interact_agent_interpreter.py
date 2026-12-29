from argparse import Namespace
from typing import TYPE_CHECKING

from rich.panel import Panel
from rich.text import Text

from consortium.api.events import EventHandler
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.enums import TaskState
from consortium.api.models.event_models import EventMessageModel
from consortium.api.models.task_models import TaskModel
from consortium.client.commands.core_commands.agents import AgentsCommand
from consortium.client.commands.interact_agent_interpreter_commands import (
    INTERACT_AGENT_INTERPRETER_COMMANDS,
)

# Not imported from the interact_agents_interpreter_commands parent module since this
# command defines a special factory function that dynamically constructs commands
# objects based on externally provided data.
from consortium.client.commands.interact_agent_interpreter_commands.agent_capability_command import (
    construct_agent_capability_command,
)
from consortium.client.interpreters.agents_interpreter import (
    COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS,
)
from consortium.client.models.context_models import InteractAgentContext
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.repl_interface.parser import ParsedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_agent_task_event_type_string_with_color,
)
from consortium.client.ui.messages import print_error, print_info, print_warning
from consortium.client.ui.prompts import create_prompt
from consortium.terminal.text import escape_text

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


class InteractAgentInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
        agent: AgentModel,
    ):
        self.agent = agent

        self._capability_command_names: set[str] = set()

        interacted_command_names = {
            command.name for command in INTERACT_AGENT_INTERPRETER_COMMANDS
        }

        super().__init__(
            prompt=create_prompt(
                location="<ansired>Agents</ansired>: "
                "<ansired>'{name}' ({agent_id})</ansired>"
            ).format(name=escape_text(agent.name), agent_id=agent.agent_id),
            commands=(
                *(
                    command
                    for command in COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS
                    if command.name not in interacted_command_names
                ),
                *INTERACT_AGENT_INTERPRETER_COMMANDS,
                # Add back in the agents command since it's removed in the
                # AGENTS_INTERPRETER_COMMANDS command list. This allows us to switch
                # out of the context of this specific agent.
                AgentsCommand,
            ),
            client_session=client_session,
            repl_state=repl_state,
        )

    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> InteractAgentContext:
        return InteractAgentContext(
            command=parsed_command.command,
            arguments=parsed_command.arguments,
            parsed_args=parsed_args,
            raw_input=parsed_command.raw_input,
            client_session=self.client_session,
            repl_state=self.repl_state,
            agent=self.agent,
        )

    async def _register_agent_capability_commands(self) -> None:
        supported = set(self.agent.supported_capabilities)
        agent_capabilities = {
            name: capability
            for name, capability in self.agent.capabilities.items()
            if name in supported
        }

        for name in self._capability_command_names:
            self.unregister_command(name)
        self._capability_command_names.clear()
        capability_names = {
            capability.name for capability in agent_capabilities.values()
        }
        for agent_capability in agent_capabilities.values():
            name = agent_capability.name
            invocation_name = name
            if name in self.commands:
                suffix = 1
                invocation_name = f"{name}_{suffix}"
                while (
                    invocation_name in self.commands
                    or invocation_name in capability_names
                ):
                    suffix += 1
                    invocation_name = f"{name}_{suffix}"
                print_warning(
                    f"Agent capability '{name}' conflicts with an interpreter command. "
                    f"Invoke the capability as '{invocation_name}'.",
                )
            command = construct_agent_capability_command(
                agent_capability=agent_capability, invocation_name=invocation_name
            )
            self.register_command(command)
            self._capability_command_names.add(invocation_name)

    async def _task_completed_event_handler(
        self,
        event: EventMessageModel,
    ) -> None:
        message = event.message
        # The event's data names the agent and carries the completed task.
        agent_id = event.data["agent_id"]
        if agent_id != self.agent.agent_id:
            return
        task = TaskModel.model_validate(event.data["task"])

        if task.event_log.entries:
            if task.status.state in (TaskState.FAILED, TaskState.ERRORED):
                print_error(message)
            elif task.status.state == TaskState.CANCELLED:
                print_warning(message)
            else:
                print_info(message)

            events_summary_text = Text()
            for idx, entry in enumerate(task.event_log.entries):
                if idx > 0:
                    events_summary_text.append("\n")
                events_summary_text.append(f"[{entry.sequence}]", style="dim white")
                events_summary_text.append(" ")
                events_summary_text.append_text(
                    Text.from_markup(
                        format_agent_task_event_type_string_with_color(
                            event_type_str=entry.event_type
                        ),
                        emoji=False,
                    )
                )
                events_summary_text.append(f": {entry.message}")

            console.print(
                Panel(
                    events_summary_text,
                    title=f"Events summary ({len(task.event_log.entries)}/{task.event_log.total_count} entries displayed)",
                    title_align="left",
                    expand=False,
                )
            )

    def get_event_handlers(self) -> dict[str, EventHandler]:
        return {
            **super().get_event_handlers(),
            "TASK_COMPLETED": self._task_completed_event_handler,
        }

    async def on_enter(self) -> None:
        await self._register_agent_capability_commands()
        if (
            self.client_session.websockets_api.connected
            and "TASK_COMPLETED" not in self._event_handlers
        ):
            self._warn_task_results_are_not_shown()

    def on_subscriptions_updated(self, previous: dict[str, EventHandler]) -> None:
        if (
            "TASK_COMPLETED" in previous
            and "TASK_COMPLETED" not in self._event_handlers
        ):
            self._warn_task_results_are_not_shown()
        elif "TASK_COMPLETED" in self._event_handlers.keys() - previous.keys():
            print_info("Task results will now be shown here.")

    @staticmethod
    def _warn_task_results_are_not_shown() -> None:
        print_warning(
            "Task results will not be shown here: your role lacks the READ_TASK "
            "permission."
        )
