from typing import TYPE_CHECKING

from prompt_toolkit import HTML

from consortium.client.commands.core_commands import CORE_COMMANDS
from consortium.client.commands.listeners_interpreter_commands import (
    LISTENERS_INTERPRETER_COMMANDS,
)
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.utils.listener_command_utils import display_all_listeners
from consortium.client.utils.listener_template_command_utils import (
    display_all_listener_templates,
)

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


COMBINED_LISTENERS_INTERPRETER_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    *(command for command in CORE_COMMANDS if command.name != "listeners"),
    *LISTENERS_INTERPRETER_COMMANDS,
)


class ListenersInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        interpreter_context: BaseInterpreterContext,
    ):
        super().__init__(
            prompt=HTML(
                "<b>Consortium (<ansiblue>Listeners</ansiblue>)\n> </b>",
            ),
            commands=COMBINED_LISTENERS_INTERPRETER_CORE_COMMANDS,
            client_session=client_session,
            interpreter_context=interpreter_context,
        )

    async def on_enter(self) -> None:
        all_listeners = await self.client_session.rest_api.get_all_listeners()
        all_listener_templates = (
            await self.client_session.rest_api.get_all_listener_templates()
        )
        display_all_listeners(all_listeners=all_listeners)
        display_all_listener_templates(
            all_listener_templates=all_listener_templates,
        )
