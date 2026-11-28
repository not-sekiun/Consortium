from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchListenersInterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import print_info


class ListenersCommand(BaseConnectedCommand):
    name = "listeners"
    description = "Switch to the listeners interpreter context to manage listeners"
    epilog = format_argparse_epilog(
        """
        Examples:
          listeners
        """,
    )

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        print_info("Switching to the listeners interpreter...")
        return SwitchListenersInterpreterSignal()
