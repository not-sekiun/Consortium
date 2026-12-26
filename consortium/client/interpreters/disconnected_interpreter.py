from prompt_toolkit import HTML

from consortium.client.commands.core_commands import DISCONNECTED_CORE_COMMANDS
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import (
    BaseDisconnectedInterpreter,
)
from consortium.client.utils.client_session_command_utils import (
    display_all_client_sessions,
)


class DisconnectedInterpreter(BaseDisconnectedInterpreter):
    def __init__(
        self,
        repl_state: ReplState,
    ):
        super().__init__(
            prompt=HTML("<b>Consortium\n> </b>"),
            commands=DISCONNECTED_CORE_COMMANDS,
            repl_state=repl_state,
        )

    async def on_enter(self) -> None:
        display_all_client_sessions(full_id=False)
