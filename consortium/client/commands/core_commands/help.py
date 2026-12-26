from __future__ import annotations

import argparse
from collections.abc import Mapping
from difflib import get_close_matches
from typing import TYPE_CHECKING, Self

from rich.table import Table
from rich.text import Text

from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseCommand,
)
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_opsec_level_string_with_color,
)
from consortium.client.ui.messages import print_error
from consortium.client.ui.tables import add_table_row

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
          help -v  # Displays the help menu listing all available commands and subcommand summaries.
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
            action="store_true",
            help="Include subcommand summaries in the help output.",
        )

    @staticmethod
    def _get_subcommand_summaries(
        parser: argparse.ArgumentParser,
    ) -> list[tuple[str, str]]:
        subcommands: list[tuple[str, str]] = []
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
                subcommands.append((subcommand_name, summary))
        return subcommands

    @classmethod
    def _print_summarized_help_menu(
        cls,
        commands: Mapping[str, BaseCommand],
        verbose: bool = False,
    ) -> None:
        if not commands:
            return

        subcommands_by_command: dict[str, list[tuple[str, str]]] = (
            {
                name: cls._get_subcommand_summaries(command.parser)
                for name, command in commands.items()
            }
            if verbose
            else {}
        )

        command_names = [command.name for command in commands.values()]
        descriptions = [command.description for command in commands.values()]
        if verbose:
            for subcommands in subcommands_by_command.values():
                for subcommand_name, subcommand_summary in subcommands:
                    command_names.append(f"- {subcommand_name}")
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

        # Sort the command groups and iterate over them to print each group table
        for group_name, group_commands in dict(sorted(command_groups.items())).items():
            table = Table(title=group_name)
            table.add_column("Command", width=command_col_width)
            table.add_column("Description", width=description_col_width)
            # Sort each group's commands by name before adding to the table
            for command in sorted(group_commands, key=lambda command: command.name):
                add_table_row(table, command.name, command.description)
                subcommands = subcommands_by_command.get(command.name, [])
                if verbose and subcommands:
                    for subcommand_name, subcommand_summary in subcommands:
                        add_table_row(table, f"- {subcommand_name}", subcommand_summary)
            console.print(table, "")

        # If agent capability commands exist, print them in a separate section with
        # their own style
        if agent_capability_commands is not None:
            opsec_col_width = max(
                len("OPSEC"),
                max(
                    len(str(opsec.level))
                    if (opsec := getattr(command, "opsec_level", None)) is not None
                    else len("N/A")
                    for command in agent_capability_commands
                ),
            )
            # An extra column adds 3 characters of padding and border.
            capability_description_col_width = max(
                1,
                min(
                    max_description_length,
                    console.width
                    - command_col_width
                    - opsec_col_width
                    - padding_width
                    - 3,
                ),
            )
            table = Table(
                title="Agent Capability Commands", title_style="italic bold red"
            )
            table.add_column("Command", width=command_col_width, style="bold red")
            table.add_column("OPSEC", width=opsec_col_width)
            table.add_column("Description", width=capability_description_col_width)
            for command in sorted(
                agent_capability_commands, key=lambda command: command.name
            ):
                opsec_level = getattr(command, "opsec_level", None)
                opsec_cell = (
                    Text.from_markup(
                        format_opsec_level_string_with_color(
                            level_str=str(opsec_level.level),
                        ),
                        emoji=False,
                    )
                    if opsec_level is not None
                    else Text("N/A", style="dim white")
                )
                add_table_row(table, command.name, opsec_cell, command.description)
                subcommands = subcommands_by_command.get(command.name, [])
                if verbose and subcommands:
                    for subcommand_name, subcommand_summary in subcommands:
                        add_table_row(
                            table,
                            f"- {subcommand_name}",
                            "",
                            subcommand_summary,
                        )
            console.print(table, "")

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
                message = f"Invalid command: {parsed_args.command_name}"
                matches = get_close_matches(parsed_args.command_name, commands, n=1)
                if matches:
                    message += f". Did you mean '{matches[0]}'?"
                print_error(message)
            # argparse colors both, and the console would escape the colors. The text is the
            # client's own or that of an installed agent.
            elif not verbose:
                print(command.summary)  # noqa: T201
            else:
                print(command.parser.format_help().rstrip())  # noqa: T201
        else:
            self._print_summarized_help_menu(commands, verbose=verbose)

        return ContinueSignal()
