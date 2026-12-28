from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchGeneratorsInterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_info


class GeneratorsCommand(BaseConnectedCommand):
    name = "generators"
    description = (
        "Switch to the generators interpreter context to manage agent generators"
    )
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
