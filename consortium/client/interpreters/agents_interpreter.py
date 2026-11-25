from typing import TYPE_CHECKING, Any

from prompt_toolkit import ANSI

from consortium.client.client_websockets_events_api import EventHandler
from consortium.client.commands.agents_interpreter_commands import (
    AGENTS_INTERPRETER_COMMANDS,
)
from consortium.client.commands.core_commands import CORE_COMMANDS
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.repl_interface.completion_store import CompletionCollection
from consortium.client.utils.agent_command_utils import display_all_agents
from consortium.client.utils.formatter_utils import format_rich_text_as_ansi
from consortium.client.utils.printer_utils import print_success

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS = [
    command for command in CORE_COMMANDS if command.name != "agents"
] + AGENTS_INTERPRETER_COMMANDS


class AgentsInterpreter(BaseConnectedInterpreter):
    completion_collections = BaseConnectedInterpreter.completion_collections + (
        CompletionCollection.AGENTS,
        CompletionCollection.TASKS,
    )

    def __init__(
        self,
        client_session: ClientSession,
        interpreter_context: BaseInterpreterContext,
    ):
        self._initial_listing_shown = False

        super().__init__(
            prompt=ANSI(
                format_rich_text_as_ansi(
                    "[bold white]Consortium ([bold red]Agents[bold white])\n> ",
                ),
            ),
            commands=COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS,
            client_session=client_session,
            interpreter_context=interpreter_context,
        )

    async def _agent_registered_event_handler(self, event: dict[str, Any]) -> None:
        agent = event["data"]
        print_success(f"New agent '{agent['name']}' ({agent['agent_id']}) checked in")

    def _get_event_handlers(self) -> dict[str, EventHandler]:
        return {"AGENT_REGISTERED": self._agent_registered_event_handler}

    async def _setup_event_handlers(self) -> None:
        await self._subscribe_to_events(self._get_event_handlers())

    def on_completion_data_updated(self, collection: CompletionCollection) -> None:
        if not self._initial_listing_shown and self._completion_store.has_snapshot(
            CompletionCollection.AGENTS
        ):
            self._initial_listing_shown = True
            display_all_agents(
                all_agents=self._completion_store.get_rows(CompletionCollection.AGENTS)
            )

    async def on_enter(self) -> None:
        await self._setup_event_handlers()
        self.on_completion_data_updated(CompletionCollection.AGENTS)
