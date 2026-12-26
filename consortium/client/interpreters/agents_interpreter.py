from typing import TYPE_CHECKING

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
    skip_list_without_permission,
)
from consortium.client.ui.prompts import create_prompt
from consortium.client.utils.commands.agents import display_all_agents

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
            prompt=create_prompt(location="<ansired>Agents</ansired>"),
            commands=COMBINED_AGENTS_INTERPRETER_CORE_COMMANDS,
            client_session=client_session,
            repl_state=repl_state,
        )

    async def on_enter(self) -> None:
        rest_api = self.client_session.rest_api
        with skip_list_without_permission(listed="agents"):
            display_all_agents(
                all_agents=await rest_api.get_all_agents(), full_id=False
            )
