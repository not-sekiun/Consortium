from argparse import ArgumentParser

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.utils.agent_generator_command_utils import (
    display_all_agent_generators,
)
from consortium.client.utils.argparse_utils import add_full_id_argument
from consortium.client.utils.formatter_utils import format_argparse_epilog


class GeneratorListCommand(BaseConnectedCommand):
    name = "list"
    description = "List all agent generators along with their essential information"
    epilog = format_argparse_epilog(
        """
        Examples:
          list
        """,
    )
    group = "Agent Generator Management Commands"

    def configure_parser(self, parser: ArgumentParser) -> None:
        add_full_id_argument(parser=parser)

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api

        display_all_agent_generators(
            all_agent_generators=await rest_api.get_all_agent_generators(),
            full_id=context.parsed_args.full_id,
        )

        return ContinueSignal()
