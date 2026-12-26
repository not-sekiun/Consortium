from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ExitClientSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import (
    BaseCommand,
)
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_info


class ExitCommand(BaseCommand[AnyContext]):
    name = "exit"
    description = "Exit the Consortium client"
    epilog = format_argparse_epilog(
        """
        Examples:
          exit
        """,
    )

    async def run(
        self,
        context: AnyContext,
    ) -> InterpreterSignal:
        print_info("Exiting...")
        return ExitClientSignal()
