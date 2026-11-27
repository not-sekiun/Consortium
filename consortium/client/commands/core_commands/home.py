from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchHomeInterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import print_info


class HomeCommand(BaseConnectedCommand):
    name = "home"
    description = "Switch to the home interpreter to manage client sessions"
    epilog = format_argparse_epilog(
        """
        Examples:
          home
        """,
    )

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        print_info("Switching to the home interpreter...")
        return SwitchHomeInterpreterSignal()
