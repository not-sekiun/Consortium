import argparse

from rich.table import Table

import consortium.client.client_config as client_config
from consortium.client.exceptions.client_interpreter_exceptions import (
    UnclosedQuotesError,
)
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.alias_models import Alias
from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import (
    BaseCommand,
)
from consortium.client.repl_interface.lexer import tokenize
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_error, print_info, print_success
from consortium.client.ui.prompts import confirm_yes_no
from consortium.client.ui.tables import add_table_row
from consortium.client.utils.commands.arguments import add_yes_argument


class AliasCommand(BaseCommand[AnyContext]):
    name = "alias"
    description = "Manage command aliases"
    epilog = format_argparse_epilog(
        """
        Examples:
          alias list
          alias load
          alias load path/to/aliases.json
          alias set my_alias "command arg1 arg2"
          alias set -g my_alias "command arg1 arg2"  # set a global alias
          alias unset my_alias

        Notes:
          Standard aliases (without -g) only expand at the first token and will not
          expand anywhere else. This is the default behavior.

          A global alias will expand as a token anywhere.

          Aliases come from the client configuration file, which this command never
          changes, and from the alias file that `set` and `unset` save to. An alias
          that is set replaces one of the same name from the configuration file until
          it is unset.

          Loading a file replaces the active aliases, without saving them. Without a
          path, the client configuration and the alias file are loaded again.
        """,
    )
    autocompletes = {"list": None, "load": None, "set": None, "unset": None}

    @staticmethod
    def _handle_load_sub_command(
        parsed_args: argparse.Namespace, repl_state: ReplState
    ) -> InterpreterSignal:
        try:
            if parsed_args.path is not None:
                base_aliases = client_config.load_aliases(path=parsed_args.path)
                saved_aliases = {}
            else:
                config = client_config.load_client_config(path=repl_state.config_path)
                base_aliases = client_config.aliases_from_config(
                    config=config.aliases, source=repl_state.config_path
                )
                saved_aliases = client_config.load_saved_aliases()
        except ConfigLoadError as exc:
            print_error(str(exc))
            return ContinueSignal()

        repl_state.base_aliases = base_aliases
        repl_state.aliases.clear()
        repl_state.aliases.update(base_aliases | saved_aliases)
        source = "" if parsed_args.path is None else f" from '{parsed_args.path}'"
        print_success(f"Loaded {len(repl_state.aliases)} aliases{source}.")
        return ContinueSignal()

    @staticmethod
    def _handle_list_sub_command(aliases: dict[str, Alias]) -> InterpreterSignal:
        table = Table()
        table.add_column("Alias")
        table.add_column("Command")
        table.add_column("Global")
        table.add_column("Source")

        for alias_name, alias in aliases.items():
            add_table_row(
                table,
                alias_name,
                alias.command,
                str(alias.is_global),
                alias.source.name,
            )

        console.print(table)

        return ContinueSignal()

    async def _handle_set_sub_command(
        self, parsed_args, repl_state: ReplState
    ) -> InterpreterSignal:
        aliases = repl_state.aliases
        alias = parsed_args.alias[0]
        command = parsed_args.command[0]
        is_global = parsed_args.is_global

        try:
            tokenize(command)
        except UnclosedQuotesError as exc:
            print_error(f"Failed to set alias '{alias}'.", exc=exc)
            return ContinueSignal()

        if alias in aliases and not parsed_args.yes:
            if not await confirm_yes_no(
                f"Alias '{alias}' already exists. Overwrite? [y/N]: "
            ):
                print_info(f"Did not overwrite alias '{alias}'")
                return ContinueSignal()

        new_alias = Alias(
            command=command,
            is_global=is_global,
            source=client_config.ALIASES_JSON_FILE,
        )
        # Only what is set at the prompt is saved, not every active alias.
        try:
            saved_aliases = client_config.load_saved_aliases()
        except ConfigLoadError as exc:
            print_error(str(exc))
            return ContinueSignal()
        saved_aliases[alias] = new_alias
        client_config.save_aliases(saved_aliases)
        aliases[alias] = new_alias
        print_success(
            f"Added alias '{alias}' to command '{command}' (global={is_global})"
        )
        return ContinueSignal()

    def _handle_unset_sub_command(
        self, parsed_args, repl_state: ReplState
    ) -> InterpreterSignal:
        aliases = repl_state.aliases
        alias = parsed_args.alias[0]

        if alias not in aliases:
            print_error(f"Alias '{alias}' not found")
            return ContinueSignal()

        source = aliases[alias].source
        if source != client_config.ALIASES_JSON_FILE:
            print_error(
                f"Alias '{alias}' comes from '{source}'. Edit that file to remove it."
            )
            return ContinueSignal()

        try:
            saved_aliases = client_config.load_saved_aliases()
        except ConfigLoadError as exc:
            print_error(str(exc))
            return ContinueSignal()
        saved_aliases.pop(alias, None)
        client_config.save_aliases(saved_aliases)
        del aliases[alias]
        print_success(f"Unset alias '{alias}'")
        if alias in repl_state.base_aliases:
            aliases[alias] = repl_state.base_aliases[alias]
            print_info(
                f"Alias '{alias}' is '{aliases[alias].command}' again, from "
                f"'{aliases[alias].source}'."
            )
        return ContinueSignal()

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        # list sub-command
        subparsers.add_parser("list", help="List all currently set aliases.")

        parser_load = subparsers.add_parser(
            "load",
            help="Replace the active aliases with those in a file, or reload them.",
        )
        parser_load.add_argument(
            "path",
            nargs="?",
            default=None,
            help=(
                "Alias file to load. Omit to reload the client configuration and the "
                "saved aliases."
            ),
        )

        # set sub-command
        parser_set = subparsers.add_parser("set", help="Set an alias.")
        parser_set.add_argument(
            "alias",
            help="The alias to set.",
            type=str,
            nargs=1,
        )
        parser_set.add_argument(
            "command",
            help="The command to alias to.",
            type=str,
            nargs=1,
        )
        parser_set.add_argument(
            "-g",
            "--global",
            # `global` is a reserved keyword in python, we cant access this arg via
            # parsed_args.global, so we set dest to is_global and access it via
            # parsed_args.is_global
            dest="is_global",
            help="Configure whether the current alias being set is a global alias (defaults to False).",
            action="store_true",
        )
        add_yes_argument(parser_set)

        # unset sub-command
        parser_unset = subparsers.add_parser("unset", help="Unset an alias.")
        parser_unset.add_argument(
            "alias",
            nargs=1,
            help="The alias to unset.",
            type=str,
        )

    async def run(
        self,
        context: AnyContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args

        if parsed_args.sub_command == "list":
            return self._handle_list_sub_command(context.repl_state.aliases)
        elif parsed_args.sub_command == "load":
            return self._handle_load_sub_command(parsed_args, context.repl_state)
        elif parsed_args.sub_command == "set":
            return await self._handle_set_sub_command(parsed_args, context.repl_state)
        elif parsed_args.sub_command == "unset":
            return self._handle_unset_sub_command(parsed_args, context.repl_state)
        else:
            raise AssertionError(f"Unknown alias sub-command {parsed_args.sub_command}")
