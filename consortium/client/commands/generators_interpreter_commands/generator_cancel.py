from argparse import ArgumentParser

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_success
from consortium.client.utils.commands.resource_ids import resolve_agent_generator_id


class GeneratorCancelCommand(BaseConnectedCommand):
    name = "cancel"
    description = (
        "Forcefully cancel the execution of a running agent generator by its ID"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          cancel 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    group = "Agent Generator Management Commands"
    autocompletes = Autocomplete.AGENT_GENERATOR_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "agent_generator_id",
            help="ID of the agent generator to cancel.",
            nargs=1,
        )

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api

        agent_generator_id = await resolve_agent_generator_id(
            rest_api=rest_api, typed_id=parsed_args.agent_generator_id[0]
        )
        if agent_generator_id is None:
            return ContinueSignal()

        # If agent generator does not exist, a RESTAPIError is raised and caught by
        # the outer try-except block
        agent_generator = await rest_api.get_agent_generator(
            agent_generator_id,
        )
        _ = await rest_api.cancel_agent_generator(
            agent_generator_id=agent_generator_id,
        )
        print_success(
            f"Cancelled agent generator: '{agent_generator.name}' "
            f"({agent_generator.agent_generator_id})",
        )

        return ContinueSignal()
