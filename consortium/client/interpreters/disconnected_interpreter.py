from prompt_toolkit import HTML

from consortium.client.commands.core_commands import CORE_COMMANDS
from consortium.client.commands.disconnected_interpreter_commands import (
    SessionCommand,
)
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.repl_interface.base_interpreter import (
    BaseDisconnectedInterpreter,
)
from consortium.client.utils.client_session_command_utils import (
    display_all_client_sessions,
)


class DisconnectedInterpreter(BaseDisconnectedInterpreter):
    def __init__(
        self,
        interpreter_context: BaseInterpreterContext,
    ):
        # The core session command is replaced with the disconnected variant rather than
        # omitted outright: there is no current client session to fall back on here, so
        # its sub-commands take the client session ID they operate on.
        combined_disconnected_interpreter_core_commands = (
            *(
                command
                for command in CORE_COMMANDS
                if command.name
                not in (
                    "home",
                    "listeners",
                    "generators",
                    "agents",
                    SessionCommand.name,
                )
            ),
            SessionCommand,
        )
        super().__init__(
            prompt=HTML("<b>Consortium\n> </b>"),
            commands=combined_disconnected_interpreter_core_commands,
            interpreter_context=interpreter_context,
        )

    async def on_enter(self) -> None:
        display_all_client_sessions()
