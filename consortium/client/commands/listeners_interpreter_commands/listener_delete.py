from argparse import ArgumentParser

from prompt_toolkit import HTML

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_list_as_multi_line_bulleted_string,
)
from consortium.client.ui.messages import print_success, print_warning
from consortium.client.ui.prompts import confirm_yes_no
from consortium.client.utils.commands.arguments import add_yes_argument
from consortium.client.utils.commands.resource_ids import resolve_listener_id


class ListenerDeleteCommand(BaseConnectedCommand):
    name = "delete"
    description = "Delete a non-running listener by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          delete 123e4567-e89b-12d3-a456-426614174000
          delete --yes 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    group = "Listener Management Commands"
    autocompletes = Autocomplete.LISTENER_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "listener_id",
            help="ID of the listener to delete.",
            nargs=1,
        )
        add_yes_argument(parser)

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

        if (
            listener.connected_agents and listener.status.state != "RUNNING"
        ):  # You can't delete a running listener
            print_warning(
                f"Listener '{listener.name}' ({listener.listener_id}) has the following connected agents:\n"
                + format_list_as_multi_line_bulleted_string(
                    [
                        f"'{agent.name}' ({agent.agent_id})"
                        for agent in listener.connected_agents
                    ],
                )
                + "\n"
            )
            confirmed = parsed_args.yes or await confirm_yes_no(
                HTML(
                    "Are you sure you want to delete this listener? This will cause "
                    "those agents to be <b><ansired>permanently "
                    "unreachable</ansired></b> (y/N): ",
                )
            )
            if not confirmed:
                return ContinueSignal()

        _ = await rest_api.delete_listener(
            listener_id=listener_id,
        )
        print_success(
            f"Deleted listener: '{listener.name}' ({listener.listener_id})",
        )

        return ContinueSignal()
