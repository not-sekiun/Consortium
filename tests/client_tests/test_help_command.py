import argparse

import pytest
from rich.console import Console

import consortium.client.commands.core_commands.help as help_module
from consortium.client.commands.core_commands.help import HelpCommand
from consortium.client.models.context_models import DisconnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.command_registry import CommandRegistry

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _SimpleCommand(BaseCommand):
    name = "ping"
    description = "Check connectivity"

    async def run(self, context) -> InterpreterSignal:
        return ContinueSignal()


class _SubcommandCommand(BaseCommand):
    name = "manage"
    description = "Manage sample resources"

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        subparsers = parser.add_subparsers(dest="sub_command", required=True)
        list_parser = subparsers.add_parser(
            "list",
            aliases=["ls"],
            help="List all sample resources.",
        )
        list_parser.add_argument("--all", action="store_true", help="Show hidden items")
        show_parser = subparsers.add_parser(
            "show",
            help="Show details for one resource.",
        )
        show_parser.add_argument("resource_id", help="Identifier of the resource")
        subparsers.add_parser("secret", help=argparse.SUPPRESS)

    async def run(self, context) -> InterpreterSignal:
        return ContinueSignal()


def _make_help_command(monkeypatch) -> tuple[HelpCommand, Console]:
    registry = CommandRegistry([_SimpleCommand, _SubcommandCommand, HelpCommand])
    help_command = registry.commands["help"]
    assert isinstance(help_command, HelpCommand)
    capture_console = Console(record=True, width=120, force_terminal=False)
    monkeypatch.setattr(help_module, "console", capture_console)
    return help_command, capture_console


async def _run_help(help_command: HelpCommand, arguments: list[str]) -> ContinueSignal:
    context = DisconnectedContext(
        command="help",
        arguments=arguments,
        raw_input=" ".join(["help", *arguments]),
        parsed_args=help_command.parse_arguments(arguments),
        repl_state=ReplState(),
    )
    signal = await help_command.run(context)
    assert isinstance(signal, ContinueSignal)
    return signal


async def test_help_default_lists_commands_without_subcommand_summaries(
    monkeypatch, capsys
):
    help_command, capture_console = _make_help_command(monkeypatch)

    await _run_help(help_command, [])

    table_output = capture_console.export_text()
    stdout = capsys.readouterr().out
    assert "manage" in table_output
    assert "Manage sample resources" in table_output
    assert "List all sample resources." not in table_output
    assert "usage: manage list" not in stdout


async def test_help_verbose_includes_subcommand_summaries_without_duplicates(
    monkeypatch, capsys
):
    help_command, capture_console = _make_help_command(monkeypatch)

    await _run_help(help_command, ["-v"])

    table_output = capture_console.export_text()
    stdout = capsys.readouterr().out
    assert "  list" in table_output
    assert "List all sample resources." in table_output
    assert "  show" in table_output
    assert "Show details for one resource." in table_output
    assert "  ls" not in table_output
    assert "==SUPPRESS==" not in table_output
    assert "usage: manage list" not in stdout


async def test_help_very_verbose_prints_expanded_subcommand_help(monkeypatch, capsys):
    help_command, capture_console = _make_help_command(monkeypatch)

    await _run_help(help_command, ["-vv"])

    table_output = capture_console.export_text()
    stdout = capsys.readouterr().out
    assert "List all sample resources." in table_output
    assert "manage list" in table_output
    assert "manage show" in table_output
    assert "usage: manage list" in stdout
    assert "--all" in stdout
    assert "usage: manage show" in stdout
    assert "resource_id" in stdout


async def test_help_for_specific_command_respects_verbosity(monkeypatch, capsys):
    help_command, capture_console = _make_help_command(monkeypatch)

    await _run_help(help_command, ["manage"])
    default_out = capsys.readouterr().out
    assert "description: Manage sample resources" in default_out
    assert "List all sample resources." not in default_out

    await _run_help(help_command, ["-v", "manage"])
    verbose_out = capsys.readouterr().out
    assert "List all sample resources." in verbose_out
    assert "Show details for one resource." in verbose_out
    assert "--all" not in verbose_out

    await _run_help(help_command, ["-vv", "manage"])
    very_verbose_out = capsys.readouterr().out
    assert "List all sample resources." in very_verbose_out
    assert "usage: manage list" in very_verbose_out
    assert "--all" in very_verbose_out
    assert "usage: manage show" in very_verbose_out
    assert "resource_id" in very_verbose_out
    assert "manage list" in capture_console.export_text()
