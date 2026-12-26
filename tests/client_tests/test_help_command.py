import argparse

import pytest
from rich.console import Console

import consortium.client.commands.core_commands.help as help_module
from consortium.api.models.agent_capability_models import AgentCapabilityModel
from consortium.client.commands.core_commands.help import HelpCommand
from consortium.client.commands.interact_agent_interpreter_commands.agent_capability_command import (
    construct_agent_capability_command,
)
from consortium.client.models.context_models import DisconnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.command_registry import CommandRegistry
from tests.client_tests.wire_payloads import wire_model

pytestmark = pytest.mark.anyio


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


@pytest.mark.parametrize(("typed", "suggested"), [("mnage", True), ("zzz", False)])
async def test_help_for_an_unknown_command_suggests_only_a_similar_one(
    monkeypatch, capsys, typed, suggested
):
    help_command, _ = _make_help_command(monkeypatch)

    await _run_help(help_command, [typed])

    shown = capsys.readouterr().out
    assert typed in shown
    assert ("'manage'" in shown) == suggested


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


async def test_help_verbose_includes_indented_subcommand_summaries_without_duplicates(
    monkeypatch, capsys
):
    help_command, capture_console = _make_help_command(monkeypatch)

    await _run_help(help_command, ["-v"])

    table_output = capture_console.export_text()
    stdout = capsys.readouterr().out
    assert "- list" in table_output
    assert "List all sample resources." in table_output
    assert "- show" in table_output
    assert "Show details for one resource." in table_output
    assert "- ls" not in table_output
    assert "  - list" not in table_output
    assert "==SUPPRESS==" not in table_output
    assert "usage: manage list" not in stdout


async def test_help_for_specific_command_respects_verbose_flag(monkeypatch, capsys):
    help_command, _ = _make_help_command(monkeypatch)

    await _run_help(help_command, ["manage"])
    default_out = capsys.readouterr().out
    assert "description: Manage sample resources" in default_out
    assert "List all sample resources." not in default_out

    await _run_help(help_command, ["-v", "manage"])
    verbose_out = capsys.readouterr().out
    assert "List all sample resources." in verbose_out
    assert "Show details for one resource." in verbose_out
    assert "--all" not in verbose_out


async def test_help_displays_opsec_column_for_agent_capabilities(monkeypatch):
    shell_cmd = construct_agent_capability_command(
        agent_capability=wire_model(
            AgentCapabilityModel,
            name="shell",
            description="Execute a shell command",
            opsec_level={
                "level": "HIGH",
                "description": "Most EDRs log or flag this.",
                "reason": "Spawns a child shell.",
            },
        )
    )
    custom_cmd = construct_agent_capability_command(
        agent_capability=wire_model(
            AgentCapabilityModel,
            name="custom",
            description="Custom command without OPSEC metadata",
            opsec_level=None,
        )
    )
    registry = CommandRegistry([HelpCommand, shell_cmd, custom_cmd])
    help_command = registry.commands["help"]
    assert isinstance(help_command, HelpCommand)

    capture_console = Console(record=True, width=120, force_terminal=False)
    monkeypatch.setattr(help_module, "console", capture_console)

    await _run_help(help_command, [])

    table_output = capture_console.export_text()
    assert "OPSEC" in table_output
    assert "HIGH" in table_output
    assert "N/A" in table_output
