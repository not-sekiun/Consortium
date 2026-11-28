from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchGeneratorsInterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import print_info


class GeneratorsCommand(BaseConnectedCommand):
    name = "generators"
    description = "Switch to the generators interpreter context to manage generators"
    epilog = format_argparse_epilog(
        """
        Examples:
          generators
        """,
    )

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        print_info("Switching to the generators interpreter...")
        return SwitchGeneratorsInterpreterSignal()
