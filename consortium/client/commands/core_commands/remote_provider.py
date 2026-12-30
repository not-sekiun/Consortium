from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter

from rich.table import Table

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_list_as_multi_line_bulleted_string,
)
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
)
from consortium.client.utils.commands.resource_ids import resolve_id


class RemoteProviderCommand(BaseConnectedCommand):
    name = "remote_provider"
    description = "Inspect connected remote providers through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          remote_provider list
          remote_provider info 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            remote_provider info --help
        """,
    )
    autocompletes = {
        "list": None,
        "info": Autocomplete.REMOTE_PROVIDER_ID,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help=(
                "List all connected remote providers along with their essential "
                "information."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  remote_provider list
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(parser=parser_list, searched_fields="provider name")
        add_limit_argument(parser=parser_list)

        parser_info = subparsers.add_parser(
            "info",
            help=(
                "Display information for a connected remote provider by its provider "
                "ID, including the templates it has registered."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  remote_provider info 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_info.add_argument(
            "provider_id",
            help="Provider ID of the remote provider to display information for.",
        )

    @staticmethod
    async def _handle_list_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        remote_providers = (
            await context.client_session.rest_api.get_all_remote_providers(
                search=parsed_args.search,
                limit=parsed_args.limit,
            )
        )
        # No event says that a provider connected or disconnected, so the provider IDs
        # to complete are fetched again after each listing.
        context.client_session.completion_store.invalidate(
            Autocomplete.REMOTE_PROVIDER_ID
        )

        table = Table(title="Remote Providers", highlight=True)
        add_id_column(table=table)
        table.add_column("Name")
        table.add_column("Remote Address")
        table.add_column("Last Seen")
        for remote_provider in remote_providers:
            add_table_row(
                table,
                create_id_cell(
                    resource_id=remote_provider.provider_id, full_id=parsed_args.full_id
                ),
                remote_provider.provider_name,
                remote_provider.remote_address,
                format_datetime_as_human_readable_str(
                    datetime_str=remote_provider.datetime_last_seen,
                    include_elapsed_time=True,
                ),
            )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_info_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        provider_id = await resolve_id(
            typed_id=parsed_args.provider_id,
            list_method=rest_api.get_all_remote_providers,
            id_field="provider_id",
            kind="remote provider",
        )
        if provider_id is None:
            return ContinueSignal()
        remote_provider = await rest_api.get_remote_provider(provider_id=provider_id)

        table = Table(title="Remote Provider Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "Provider ID", remote_provider.provider_id)
        add_table_row(table, "Name", remote_provider.provider_name)
        add_table_row(table, "Protocol Version", remote_provider.protocol_version)
        add_table_row(table, "Remote Address", remote_provider.remote_address)
        add_table_row(
            table,
            "Datetime Connected",
            format_datetime_as_human_readable_str(
                datetime_str=remote_provider.datetime_connected,
                include_elapsed_time=True,
            ),
        )
        add_table_row(
            table,
            "Datetime Last Seen",
            format_datetime_as_human_readable_str(
                datetime_str=remote_provider.datetime_last_seen,
                include_elapsed_time=True,
            ),
        )
        add_table_row(
            table,
            "Registered Agent Templates",
            format_list_as_multi_line_bulleted_string(
                [
                    f"{agent_template.label} ({agent_template.agent_template_id})"
                    for agent_template in remote_provider.registered_agent_templates
                ]
            )
            if remote_provider.registered_agent_templates
            else "None",
        )
        add_table_row(
            table,
            "Registered Listener Templates",
            format_list_as_multi_line_bulleted_string(
                [
                    f"{listener_template.label} "
                    f"({listener_template.listener_template_id})"
                    for listener_template in remote_provider.registered_listener_templates
                ]
            )
            if remote_provider.registered_listener_templates
            else "None",
        )
        console.print(table, "")

        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown remote_provider sub-command '{parsed_args.sub_command}'"
                )
