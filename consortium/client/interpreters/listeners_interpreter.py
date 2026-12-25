from typing import TYPE_CHECKING

from prompt_toolkit import HTML

from consortium.client.commands.core_commands import (
    CONNECTED_CORE_COMMANDS,
    ListenersCommand,
)
from consortium.client.commands.listeners_interpreter_commands import (
    LISTENERS_INTERPRETER_COMMANDS,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
    skip_list_without_permission,
)
from consortium.client.utils.listener_command_utils import display_all_listeners
from consortium.client.utils.listener_template_command_utils import (
    display_all_listener_templates,
)

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


COMBINED_LISTENERS_INTERPRETER_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    *(
        command
        for command in CONNECTED_CORE_COMMANDS
        if command is not ListenersCommand
    ),
    *LISTENERS_INTERPRETER_COMMANDS,
)


class ListenersInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
    ):
        super().__init__(
            prompt=HTML(
                "<b>Consortium (<ansiblue>Listeners</ansiblue>)\n> </b>",
            ),
            commands=COMBINED_LISTENERS_INTERPRETER_CORE_COMMANDS,
            client_session=client_session,
            repl_state=repl_state,
        )

    async def on_enter(self) -> None:
        rest_api = self.client_session.rest_api
        with skip_list_without_permission(listed="listeners"):
            display_all_listeners(
                all_listeners=await rest_api.get_all_listeners(), full_id=False
            )
        with skip_list_without_permission(listed="listener templates"):
            display_all_listener_templates(
                all_listener_templates=await rest_api.get_all_listener_templates(),
                full_id=False,
            )
