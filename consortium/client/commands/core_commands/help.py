from __future__ import annotations

import argparse
from collections.abc import Mapping
from typing import TYPE_CHECKING, Self

from rich.table import Table

from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseCommand,
)
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import console, print_error

if TYPE_CHECKING:
    from consortium.client.repl_interface.command_registry import CommandRegistry


class HelpCommand(BaseCommand[AnyContext]):
    name = "help"
    description = (
        "Display help menu for the current interpreter, or for a specific command"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          help  # Displays the help menu listing all available commands.
          help  -v  # Displays the help menu listing all available commands and sub command summary.
          help  -vv  # Displays the help menu listing all available commands and an expanded sub command help menu.
          help banner
        """,
    )
    autocompletes = Autocomplete.COMMANDS

    def __init__(self, command_registry: CommandRegistry) -> None:
        self._command_registry = command_registry
        super().__init__()

    @classmethod
    def from_registry(cls, command_registry: CommandRegistry) -> Self:
        return cls(command_registry=command_registry)

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "command_name",
            nargs="?",
            help="Name of the command to display the help summary for.",
        )
        parser.add_argument(
            "-v",
            "--verbose",
            action="count",
            default=0,
            help=(
                "Increase help verbosity (-v for subcommand summaries, "
                "-vv for expanded subcommand help)."
            ),
        )

    @staticmethod
    def _get_subcommand_parsers(
        parser: argparse.ArgumentParser,
    ) -> list[tuple[str, str, argparse.ArgumentParser]]:
        subcommands: list[tuple[str, str, argparse.ArgumentParser]] = []
        seen_parsers: set[int] = set()
        for action in parser._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            help_by_name = {
                choice_action.dest: (
                    choice_action.help
                    if isinstance(choice_action.help, str)
                    and choice_action.help is not argparse.SUPPRESS
                    else ""
                )
                for choice_action in action._choices_actions
            }
            for subcommand_name, subparser in action.choices.items():
                if id(subparser) in seen_parsers:
                    continue
                seen_parsers.add(id(subparser))
                summary = (
                    help_by_name.get(subcommand_name) or subparser.description or ""
                )
                subcommands.append((subcommand_name, summary, subparser))
        return subcommands

    @classmethod
    def _print_expanded_subcommand_help(
        cls,
        command: BaseCommand,
        subcommands: list[tuple[str, str, argparse.ArgumentParser]],
    ) -> None:
        for subcommand_name, _, subparser in subcommands:
            console.rule(f"[bold]{command.name} {subcommand_name}[/bold]", align="left")
            print(subparser.format_help().rstrip())
            print()

    @classmethod
    def _print_summarized_help_menu(
        cls,
        commands: Mapping[str, BaseCommand],
        verbose: int = 0,
    ) -> None:
        if not commands:
            return

        subcommands_by_command: dict[
            str, list[tuple[str, str, argparse.ArgumentParser]]
        ] = (
            {
                name: cls._get_subcommand_parsers(command.parser)
                for name, command in commands.items()
            }
            if verbose >= 1
            else {}
        )

        command_names = [command.name for command in commands.values()]
        descriptions = [command.description for command in commands.values()]
        if verbose >= 1:
            for subcommands in subcommands_by_command.values():
                for subcommand_name, subcommand_summary, _ in subcommands:
                    command_names.append(f"  {subcommand_name}")
                    descriptions.append(subcommand_summary)

        command_col_width = max(len(name) for name in command_names)
        max_description_length = max(len(description) for description in descriptions)
        # Command column has 4 characters of padding, table borders and space.
        # Description column has 3 characters of padding, space on left and space and
        # border on right.
        padding_width = 7
        description_col_width = max(
            1,
            min(
                max_description_length,
                console.width - command_col_width - padding_width,
            ),
        )

        command_groups: dict[str, list[BaseCommand]] = {}
        # Group commands by their specified group or default to "General Commands"
        for command in commands.values():
            # "General Commands" is the default group if no group is specified
            group = command.group or "General Commands"
            if group not in command_groups:
                command_groups[group] = [command]
            else:
                command_groups[group].append(command)

        # If agent capability commands exist, remove them from the set of command
        # groups. We want to print them in a separate section at the end with its own
        # style
        agent_capability_commands = command_groups.get("Agent Capability Commands")
        if agent_capability_commands is not None:
            del command_groups["Agent Capability Commands"]

        ordered_commands_with_subcommands: list[
            tuple[BaseCommand, list[tuple[str, str, argparse.ArgumentParser]]]
        ] = []

        # Sort the command groups and iterate over them to print each group table
        for group_name, group_commands in dict(sorted(command_groups.items())).items():
            table = Table(title=group_name)
            table.add_column("Command", width=command_col_width)
            table.add_column("Description", width=description_col_width)
            # Sort each group's commands by name before adding to the table
            for command in sorted(group_commands, key=lambda command: command.name):
                table.add_row(command.name, command.description)
                subcommands = subcommands_by_command.get(command.name, [])
                if verbose >= 1 and subcommands:
                    for subcommand_name, subcommand_summary, _ in subcommands:
                        table.add_row(f"  {subcommand_name}", subcommand_summary)
                    ordered_commands_with_subcommands.append((command, subcommands))
            console.print(table, "")

        # If agent capability commands exist, print them in a separate section with
        # their own style
        if agent_capability_commands is not None:
            table = Table(
                title="Agent Capability Commands", title_style="italic bold red"
            )
            table.add_column("Command", width=command_col_width, style="bold red")
            table.add_column("Description", width=description_col_width)
            for command in sorted(
                agent_capability_commands, key=lambda command: command.name
            ):
                table.add_row(command.name, command.description)
                subcommands = subcommands_by_command.get(command.name, [])
                if verbose >= 1 and subcommands:
                    for subcommand_name, subcommand_summary, _ in subcommands:
                        table.add_row(f"  {subcommand_name}", subcommand_summary)
                    ordered_commands_with_subcommands.append((command, subcommands))
            console.print(table, "")

        if verbose >= 2:
            for command, subcommands in ordered_commands_with_subcommands:
                cls._print_expanded_subcommand_help(command, subcommands)

    async def run(
        self,
        context: AnyContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args
        commands = self._command_registry.commands
        verbose = parsed_args.verbose

        if parsed_args.command_name:
            command = commands.get(parsed_args.command_name)
            if command is None:
                print_error(f"Invalid command: {parsed_args.command_name}")
            elif verbose == 0:
                print(command.summary)
            else:
                print(command.parser.format_help().rstrip())
                if verbose >= 2:
                    subcommands = self._get_subcommand_parsers(command.parser)
                    if subcommands:
                        print()
                        self._print_expanded_subcommand_help(command, subcommands)
        else:
            self._print_summarized_help_menu(commands, verbose=verbose)

        return ContinueSignal()
