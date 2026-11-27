from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchAgentsInterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import print_info


class AgentsCommand(BaseConnectedCommand):
    name = "agents"
    description = "Switch to the agents interpreter context to manage agents"
    epilog = format_argparse_epilog(
        """
        Examples:
          agents
        """,
    )

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        print_info("Switching to the agents interpreter...")
        return SwitchAgentsInterpreterSignal()
