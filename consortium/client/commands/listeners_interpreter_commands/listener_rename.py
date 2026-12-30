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
from consortium.client.utils.commands.resource_ids import resolve_listener_id


class ListenerRenameCommand(BaseConnectedCommand):
    name = "rename"
    description = "Set the name of a listener by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          rename 123e4567-e89b-12d3-a456-426614174000 "New name"
        """,
    )
    group = "Listener Management Commands"
    autocompletes = Autocomplete.LISTENER_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "listener_id",
            help="ID of the listener to rename.",
            nargs=1,
        )
        parser.add_argument(
            "name",
            help="New name to assign to the listener.",
            nargs=1,
        )

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api

        listener_id = await resolve_listener_id(
            rest_api=rest_api, typed_id=parsed_args.listener_id[0]
        )
        if listener_id is None:
            return ContinueSignal()

        listener = await rest_api.get_listener(
            listener_id=listener_id,
        )
        await rest_api.update_listener(
            listener_id=listener_id,
            name=parsed_args.name[0],
        )
        print_success(
            f"Renamed listener '{listener.name}' ({listener.listener_id}) "
            f"to '{parsed_args.name[0]}'",
        )

        return ContinueSignal()
