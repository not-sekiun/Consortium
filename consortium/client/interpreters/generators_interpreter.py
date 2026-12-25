from typing import TYPE_CHECKING

from prompt_toolkit import HTML

from consortium.client.commands.core_commands import (
    CONNECTED_CORE_COMMANDS,
    GeneratorsCommand,
)
from consortium.client.commands.generators_interpreter_commands import (
    GENERATORS_INTERPRETER_COMMANDS,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
    skip_list_without_permission,
)
from consortium.client.utils.agent_generator_command_utils import (
    display_all_agent_generators,
)
from consortium.client.utils.agent_template_command_utils import (
    display_all_agent_templates,
)

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession

COMBINED_GENERATORS_INTERPRETER_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    *(
        command
        for command in CONNECTED_CORE_COMMANDS
        if command is not GeneratorsCommand
    ),
    *GENERATORS_INTERPRETER_COMMANDS,
)


class GeneratorsInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
    ):
        super().__init__(
            prompt=HTML(
                "<b>Consortium (<ansigreen>Generators</ansigreen>)\n> </b>",
            ),
            commands=COMBINED_GENERATORS_INTERPRETER_CORE_COMMANDS,
            client_session=client_session,
            repl_state=repl_state,
        )

    async def on_enter(self) -> None:
        rest_api = self.client_session.rest_api
        with skip_list_without_permission(listed="agent generators"):
            display_all_agent_generators(
                all_agent_generators=await rest_api.get_all_agent_generators(),
                full_id=False,
            )
        with skip_list_without_permission(listed="agent templates"):
            display_all_agent_templates(
                all_agent_templates=await rest_api.get_all_agent_templates(),
                full_id=False,
            )
