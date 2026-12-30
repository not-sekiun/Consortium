from argparse import ArgumentParser

from rich.table import Table
from rich.text import Text

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_dict_as_multi_line_key_value_string,
    format_list_as_multi_line_bulleted_string,
    format_listener_state_string_with_color,
)
from consortium.client.ui.tables import add_table_row
from consortium.client.utils.commands.arguments import positive_int
from consortium.client.utils.commands.event_logs import create_event_log_table
from consortium.client.utils.commands.resource_ids import resolve_listener_id


class ListenerInfoCommand(BaseConnectedCommand):
    name = "info"
    description = "Display information about a listener by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          info 123e4567-e89b-12d3-a456-426614174000
          info 123e4567  # The start of an ID is enough
          info 123e4567-e89b-12d3-a456-426614174000 --limit 20  # Show last 20 event log entries (tail)
          info 123e4567-e89b-12d3-a456-426614174000 --offset 0 --limit 5  # Show first 5 event log entries
          info 123e4567-e89b-12d3-a456-426614174000 --offset -5 --limit 10  # Show 10 entries starting from 5th from end
        """,
    )
    group = "Listener Management Commands"
    autocompletes = Autocomplete.LISTENER_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "listener_id",
            help="ID of the listener to display information for.",
            nargs=1,
        )
        parser.add_argument(
            "-l",
            "--limit",
            help=(
                "Maximum number of event log entries to return. "
                "When specified without --offset, returns the last N entries (tail). "
                "Must be a positive integer. Default is 10."
            ),
            type=positive_int,
            default=None,
        )
        parser.add_argument(
            "-o",
            "--offset",
            help=(
                "Starting position in the event log. Positive values start from the "
                "beginning, negative values offset from the end. "
                "If not specified, returns the tail (last N entries based on limit)."
            ),
            type=int,
            default=None,
        )

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api

        listener_id = await resolve_listener_id(
            rest_api=rest_api, typed_id=parsed_args.listener_id[0]
        )
        if listener_id is None:
            return ContinueSignal()

        listener = await rest_api.get_listener(
            listener_id,
            limit=parsed_args.limit,
            offset=parsed_args.offset,
        )
        table = Table(title="Listener Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(
            table,
            "Listener ID",
            listener.listener_id,
        )
        add_table_row(table, "Name", listener.name)
        add_table_row(table, "Description", listener.description)
        add_table_row(table, "Endpoint", listener.endpoint)
        add_table_row(
            table,
            "Listener Type",
            listener.listener_type,
        )
        add_table_row(
            table,
            "Compatible Agent Templates",
            format_list_as_multi_line_bulleted_string(
                input_list=[
                    agent_template.name
                    for agent_template in listener.compatible_agent_templates
                ]
            ),
        )
        status_text = Text.from_markup(
            format_listener_state_string_with_color(listener.status.state),
            emoji=False,
        )
        if listener.status.error:
            status_text.append(f"({listener.status.error.message})")
        add_table_row(table, "Status", status_text)
        add_table_row(
            table,
            "Parameters",
            format_dict_as_multi_line_key_value_string(input_dict=listener.parameters),
        )
        add_table_row(
            table,
            "Datetime Created",
            format_datetime_as_human_readable_str(
                datetime_str=listener.datetime_created, include_elapsed_time=True
            ),
        )
        add_table_row(
            table,
            "Connected Agents",
            format_list_as_multi_line_bulleted_string(
                input_list=[
                    f"'{agent.name}' ({agent.agent_id})"
                    for agent in listener.connected_agents
                ],
            ),
        )
        add_table_row(
            table,
            "Creating Listener Template",
            f"'{listener.creating_listener_template.name}' "
            f"({listener.creating_listener_template.listener_template_id})",
        )

        event_log_table = create_event_log_table(
            event_log=listener.event_log,
            title="Listener Event Log",
        )

        console.print(table, "")
        console.print(event_log_table, "")

        return ContinueSignal()
