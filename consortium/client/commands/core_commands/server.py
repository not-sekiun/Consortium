from argparse import ArgumentParser, RawDescriptionHelpFormatter

from rich.table import Table
from rich.text import Text

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.utils.formatter_utils import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_list_as_multi_line_bulleted_string,
)
from consortium.client.utils.printer_utils import console


class ServerCommand(BaseConnectedCommand):
    name = "server"
    description = (
        "Inspect server configuration and release information through its sub-commands"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          server config
          server release

        Notes:
          Every sub-command carries its own help, for example:
            server config --help
        """,
    )
    autocompletes = {
        "config": None,
        "release": None,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        subparsers.add_parser(
            "config",
            help="Display the server's runtime configuration.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  server config
                """,
            ),
        )

        subparsers.add_parser(
            "release",
            help="Display the server's release version, codename, and release date.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  server release
                """,
            ),
        )

    @staticmethod
    async def _handle_config_sub_command(
        context: ConnectedContext,
    ) -> InterpreterSignal:
        config = await context.client_session.rest_api.get_server_config()

        whitelist = config["remote_host_whitelist"]
        blacklist = config["remote_host_blacklist"]
        table = Table(title="Server Configuration", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        table.add_row("Local Host", Text(str(config["local_host"])))
        table.add_row("Local Port", Text(str(config["local_port"])))
        table.add_row(
            "Remote Host Whitelist",
            Text(format_list_as_multi_line_bulleted_string(whitelist))
            if whitelist
            else "None",
        )
        table.add_row(
            "Remote Host Blacklist",
            Text(format_list_as_multi_line_bulleted_string(blacklist))
            if blacklist
            else "None",
        )
        table.add_row(
            "Server Header",
            Text(str(config["server_header"]))
            if config["server_header"] is not None
            else "None",
        )
        table.add_row(
            "SSL Keyfile",
            Text(str(config["ssl_keyfile"]))
            if config["ssl_keyfile"] is not None
            else "None",
        )
        table.add_row(
            "SSL Certfile",
            Text(str(config["ssl_certfile"]))
            if config["ssl_certfile"] is not None
            else "None",
        )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_release_sub_command(
        context: ConnectedContext,
    ) -> InterpreterSignal:
        release = await context.client_session.rest_api.get_server_release()

        table = Table(title="Server Release Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        table.add_row("Version", Text(str(release["version"])))
        table.add_row("Codename", Text(str(release["codename"])))
        table.add_row(
            "Datetime Released",
            format_datetime_as_human_readable_str(
                datetime_str=str(release["datetime_released"]),
                include_elapsed_time=True,
            )
            if release["datetime_released"] is not None
            else "Unknown",
        )
        console.print(table, "")

        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        match context.parsed_args.sub_command:
            case "config":
                return await self._handle_config_sub_command(context=context)
            case "release":
                return await self._handle_release_sub_command(context=context)
            case _:
                raise AssertionError(
                    f"Unknown server sub-command '{context.parsed_args.sub_command}'"
                )
