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


class ListenerCancelCommand(BaseConnectedCommand):
    name = "cancel"
    description = "Forcefully cancel the execution of a running listener by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          cancel 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    group = "Listener Management Commands"
    autocompletes = Autocomplete.LISTENER_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "listener_id",
            help="ID of the listener to cancel.",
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

        # If listener does not exist, a RESTAPIError is raised and caught by the
        # outer try-except block
        listener = await rest_api.get_listener(
            listener_id,
        )
        _ = await rest_api.cancel_listener(
            listener_id=listener_id,
        )
        print_success(
            f"Cancelled listener: '{listener.name}' ({listener.listener_id})",
        )

        return ContinueSignal()
