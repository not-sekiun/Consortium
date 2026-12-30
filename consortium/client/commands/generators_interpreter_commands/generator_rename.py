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


class GeneratorRenameCommand(BaseConnectedCommand):
    name = "rename"
    description = "Set the name of an agent generator by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          rename 123e4567-e89b-12d3-a456-426614174000 "New name"
        """,
    )
    group = "Agent Generator Management Commands"
    autocompletes = Autocomplete.AGENT_GENERATOR_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "agent_generator_id",
            help="ID of the agent generator to rename.",
            nargs=1,
        )
        parser.add_argument(
            "name",
            help="New name to assign to the agent generator.",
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

        agent_generator = await rest_api.get_agent_generator(
            agent_generator_id=agent_generator_id,
        )
        await rest_api.update_agent_generator(
            agent_generator_id=agent_generator_id,
            name=parsed_args.name[0],
        )
        print_success(
            f"Renamed agent generator '{agent_generator.name}' ({agent_generator.agent_generator_id}) "
            f"to '{parsed_args.name[0]}'",
        )

        return ContinueSignal()
