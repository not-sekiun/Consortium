from typing import TYPE_CHECKING

from consortium.client.commands.core_commands import CONNECTED_CORE_COMMANDS
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.ui.prompts import create_prompt

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


class HomeInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
    ):
        # The session command this interpreter used to own is a core command now, so the
        # home interpreter is left with nothing but the core commands.
        super().__init__(
            prompt=create_prompt(location="Home"),
            commands=CONNECTED_CORE_COMMANDS,
            client_session=client_session,
            repl_state=repl_state,
        )
