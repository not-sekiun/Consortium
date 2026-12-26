from consortium.client.commands.core_commands import DISCONNECTED_CORE_COMMANDS
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import (
    BaseDisconnectedInterpreter,
)
from consortium.client.ui.prompts import create_prompt
from consortium.client.utils.commands.client_sessions import display_all_client_sessions


class DisconnectedInterpreter(BaseDisconnectedInterpreter):
    def __init__(
        self,
        repl_state: ReplState,
    ):
        super().__init__(
            prompt=create_prompt(location=None),
            commands=DISCONNECTED_CORE_COMMANDS,
            repl_state=repl_state,
        )

    async def on_enter(self) -> None:
        display_all_client_sessions(full_id=False)
