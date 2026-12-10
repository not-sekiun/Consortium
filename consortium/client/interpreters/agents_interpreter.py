from typing import TYPE_CHECKING

from prompt_toolkit import HTML

from consortium.api.events import EventHandler
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.event_models import EventMessageModel
from consortium.client.commands.agents_interpreter_commands import (
    AGENTS_INTERPRETER_COMMANDS,
)
from consortium.client.commands.core_commands import (
    CONNECTED_CORE_COMMANDS,
    AgentsCommand,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.utils.agent_command_utils import display_all_agents
from consortium.client.utils.printer_utils import print_success

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    *(command for command in CONNECTED_CORE_COMMANDS if command is not AgentsCommand),
    *AGENTS_INTERPRETER_COMMANDS,
)


class AgentsInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
    ):
        super().__init__(
            prompt=HTML("<b>Consortium (<ansired>Agents</ansired>)\n> </b>"),
            commands=COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS,
            client_session=client_session,
            repl_state=repl_state,
        )

    async def _agent_registered_event_handler(self, event: EventMessageModel) -> None:
        # The event's data is the registered agent.
        agent = AgentModel.model_validate(event.data)
        print_success(f"New agent '{agent.name}' ({agent.agent_id}) checked in")

    def get_event_handlers(self) -> dict[str, EventHandler]:
        return {"AGENT_REGISTERED": self._agent_registered_event_handler}

    async def on_enter(self) -> None:
        all_agents = await self.client_session.rest_api.typed.get_all_agents()
        display_all_agents(all_agents=all_agents)
