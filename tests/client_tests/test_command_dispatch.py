from argparse import ArgumentParser
from unittest.mock import AsyncMock, Mock

import pytest

from consortium.client.client_session import ClientSession
from consortium.client.commands.core_commands.client_session import (
    ConnectedSessionCommand,
    DisconnectedSessionCommand,
)
from consortium.client.commands.core_commands.exec import ExecCommand
from consortium.client.commands.core_commands.rc import RcCommand
from consortium.client.commands.generators_interpreter_commands.generator_update import (
    GeneratorUpdateCommand,
)
from consortium.client.commands.interact_agent_interpreter_commands.agent_capability_command import (
    construct_agent_capability_command,
)
from consortium.client.commands.listeners_interpreter_commands.listener_update import (
    ListenerUpdateCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_set_option import (
    AgentTemplateSetOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_set_option import (
    ListenerTemplateSetOptionCommand,
)
from consortium.client.models.alias_models import Alias
from consortium.client.models.context_models import (
    AnyContext,
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
    SwitchHomeInterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
    BaseDisconnectedInterpreter,
    _BaseInterpreter,
)
from consortium.client.repl_interface.parser import ParsedCommand

pytestmark = pytest.mark.anyio


class _InspectCommand(BaseCommand[AnyContext]):
    name = "inspect"

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument("value", type=int)

    async def run(self, context: AnyContext) -> InterpreterSignal:
        return SwitchHomeInterpreterSignal()


class _TextCommand(_InspectCommand):
    name = "text"

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument("values", nargs="*")


def _interpreter(command: BaseCommand, connected: bool = False) -> _BaseInterpreter:
    if connected:
        session = object.__new__(ClientSession)
        session.completion_store = None
        return BaseConnectedInterpreter(
            prompt="> ",
            commands=[command],
            client_session=session,
            repl_state=ReplState(),
        )
    return BaseDisconnectedInterpreter(
        prompt="> ",
        commands=[command],
        repl_state=ReplState(),
    )


def _input(command: str, arguments: list[str]) -> ParsedCommand:
    return ParsedCommand(
        command=command,
        arguments=arguments,
        raw_input=" ".join([command, *arguments]),
    )


def _parse(interpreter: _BaseInterpreter, raw_input: str) -> ParsedCommand:
    return interpreter.command_registry.parse_input_string(
        raw_input, interpreter.repl_state.aliases
    )


async def _dispatch(
    interpreter: _BaseInterpreter, parsed_command: ParsedCommand
) -> InterpreterSignal:
    return await interpreter.command_registry.dispatch(
        parsed_command, interpreter._build_command_context
    )


@pytest.mark.parametrize("connected", [False, True])
async def test_dispatch_parses_once_and_supplies_the_execution_context(connected):
    command = _InspectCommand()
    command.parse_arguments = Mock(wraps=command.parse_arguments)
    command.run = AsyncMock(wraps=command.run)
    interpreter = _interpreter(command, connected=connected)
    parsed_command = _input(command.name, ["42"])

    signal = await _dispatch(interpreter, parsed_command)

    command.parse_arguments.assert_called_once_with(["42"])
    command.run.assert_awaited_once()
    context = command.run.call_args.kwargs["context"]
    assert isinstance(context, ConnectedContext if connected else DisconnectedContext)
    assert context.command == command.name
    assert context.arguments == ["42"]
    assert context.arguments is parsed_command.arguments
    assert context.raw_input == parsed_command.raw_input
    assert context.parsed_args.value == 42
    assert context.repl_state is interpreter.repl_state
    if connected:
        assert context.client_session is interpreter.client_session
    assert isinstance(signal, SwitchHomeInterpreterSignal)


@pytest.mark.parametrize("connected", [False, True])
async def test_alias_input_is_tokenized_parsed_and_dispatched(connected):
    command = _InspectCommand()
    command.run = AsyncMock(return_value=SwitchHomeInterpreterSignal())
    interpreter = _interpreter(command=command, connected=connected)
    interpreter.repl_state.aliases["short"] = Alias(command="inspect", is_global=False)
    raw_input = "short '42'"

    parsed_command = _parse(interpreter, raw_input)
    signal = await _dispatch(interpreter, parsed_command)

    command.run.assert_awaited_once()
    context = command.run.call_args.kwargs["context"]
    assert context.command == "inspect"
    assert context.arguments == ["42"]
    assert context.parsed_args.value == 42
    assert context.raw_input == raw_input
    assert isinstance(signal, SwitchHomeInterpreterSignal)


@pytest.mark.parametrize(
    ("arguments", "output"),
    [
        (["--help"], "usage:"),
        ([], "required"),
        (["invalid"], "invalid int value"),
        (["42", "--unknown"], "unrecognized arguments"),
    ],
)
async def test_dispatch_returns_to_the_prompt_without_executing(
    arguments, output, capsys
):
    command = _InspectCommand()
    command.run = AsyncMock()
    interpreter = _interpreter(command)

    signal = await _dispatch(interpreter, _input(command.name, arguments))

    assert isinstance(signal, ContinueSignal)
    command.run.assert_not_awaited()
    captured = capsys.readouterr()
    assert output in captured.out + captured.err


@pytest.mark.parametrize(
    ("raw_input", "expected"),
    [
        ('short "" tail', ["", "tail"]),
        ("short\t''\ttail", ["", "tail"]),
        ("short value\\", ["value\\"]),
        (r"short 'C:\dir\'", ["C:\\dir\\"]),
        (r"short '\\server\share'", [r"\\server\share"]),
        (r'short "C:\temp\new.txt"', [r"C:\temp\new.txt"]),
        (r"short 'it'\''s'", ["it's"]),
        ("short one\u00a0two", ["one\u00a0two"]),
    ],
)
async def test_argument_content_survives_alias_expansion_and_dispatch(
    raw_input, expected
):
    command = _TextCommand()
    command.run = AsyncMock(return_value=ContinueSignal())
    interpreter = _interpreter(command)
    interpreter.repl_state.aliases["short"] = Alias(command="text", is_global=False)

    parsed_command = _parse(interpreter, raw_input)
    await _dispatch(interpreter, parsed_command)

    context = command.run.call_args.kwargs["context"]
    assert context.arguments == expected
    assert context.parsed_args.values == expected
    assert context.raw_input == raw_input


async def test_dispatch_does_not_swallow_an_exit_from_execution():
    command = _InspectCommand()
    command.run = AsyncMock(side_effect=SystemExit(7))
    interpreter = _interpreter(command)

    with pytest.raises(SystemExit) as raised:
        await _dispatch(interpreter, _input(command.name, ["42"]))

    assert raised.value.code == 7


@pytest.mark.parametrize(
    ("command_factory", "arguments", "error"),
    [
        (ExecCommand, [], "shell_command"),
        (RcCommand, [], "resource_file"),
        (ConnectedSessionCommand, ["connect", "-c"], "expected one argument"),
        (
            ConnectedSessionCommand,
            ["connect", "-c", "-u", "operator"],
            "expected one argument",
        ),
        (DisconnectedSessionCommand, ["connect", "-c"], "expected one argument"),
    ],
)
async def test_dispatch_runs_custom_argument_validation(
    command_factory, arguments, error, capsys
):
    command = command_factory()
    command.run = AsyncMock()
    interpreter = _interpreter(command)

    signal = await _dispatch(interpreter, _input(command.name, arguments))

    assert isinstance(signal, ContinueSignal)
    command.run.assert_not_awaited()
    assert error in capsys.readouterr().err


@pytest.mark.parametrize(
    "command_factory",
    [
        GeneratorUpdateCommand,
        ListenerUpdateCommand,
        AgentTemplateSetOptionCommand,
        ListenerTemplateSetOptionCommand,
        lambda: construct_agent_capability_command(
            {"name": "inspect", "description": "Inspect an agent", "options": {}},
        ),
    ],
)
async def test_full_help_needs_no_required_arguments_and_restores_epilog(
    command_factory, capsys
):
    command = command_factory()
    original_epilog = command.parser.epilog
    command.run = AsyncMock()
    interpreter = _interpreter(command)

    signal = await _dispatch(interpreter, _input(command.name, ["--help-full"]))

    assert isinstance(signal, ContinueSignal)
    command.run.assert_not_awaited()
    assert command.parser.epilog == original_epilog
    captured = capsys.readouterr()
    assert "usage:" in captured.out
    assert "Examples:" in captured.out
    assert not captured.err


# ---------------------------------------------------------------------------
# CommandRegistry management & ExtendedHelpAction
# ---------------------------------------------------------------------------


async def test_registry_register_replace_unregister_and_class_instantiation():
    from consortium.client.repl_interface.autocompletes import Autocomplete
    from consortium.client.repl_interface.command_registry import CommandRegistry

    class _ManagedCommand(BaseCommand):
        name = "manage"
        description = "Initial"
        autocompletes = {
            Autocomplete.COMMANDS: None,
            "target": Autocomplete.AGENT_ID,
        }

        async def run(self, context):
            return ContinueSignal()

    registry = CommandRegistry()
    command = _ManagedCommand()
    registry.register(command)
    commands_ref = registry.commands
    assert commands_ref == {"manage": command}
    assert registry.get_autocompletes_root() == {
        "manage": {
            Autocomplete.COMMANDS: None,
            "target": {Autocomplete.AGENT_ID: None},
        }
    }

    replacement = _ManagedCommand()
    replacement.description = "Replaced"
    registry.register(replacement)
    assert registry.commands is commands_ref
    assert registry.commands["manage"] is replacement

    registry.unregister("manage")
    assert registry.commands == {}
    assert registry.get_autocompletes_root() == {}
    with pytest.raises(KeyError):
        registry.unregister("manage")

    first = CommandRegistry([_ManagedCommand])
    second = CommandRegistry([_ManagedCommand])
    assert first.commands["manage"] is not second.commands["manage"]


async def test_registry_from_registry_unknown_command_and_invalid_specs(capsys):
    from consortium.client.repl_interface.command_registry import CommandRegistry

    seen = []

    class _RegistryAwareCommand(BaseCommand):
        name = "aware"

        def __init__(self, command_registry):
            self.command_registry = command_registry
            seen.append(command_registry)
            super().__init__()

        @classmethod
        def from_registry(cls, command_registry):
            return cls(command_registry)

        async def run(self, context):
            return ContinueSignal()

    registry = CommandRegistry([_RegistryAwareCommand])
    assert seen == [registry]
    assert registry.commands["aware"].command_registry is registry

    factory = Mock()
    signal = await registry.dispatch(registry.parse_input_string("missing"), factory)
    assert isinstance(signal, ContinueSignal)
    factory.assert_not_called()
    assert "Command 'missing' not found" in capsys.readouterr().out

    for invalid in (object, "inspect", 123):
        with pytest.raises(TypeError):
            registry.register(invalid)


def test_extended_help_action_order_double_dash_and_restore(capsys, monkeypatch):
    from consortium.client.repl_interface.argparse_actions import ExtendedHelpAction

    parser = ArgumentParser(epilog="Brief help")
    parser.add_argument("value")
    parser.add_argument("--count", type=int)
    parser.add_argument(
        "--help-full",
        action=ExtendedHelpAction,
        epilog="Extended examples",
    )

    with pytest.raises(SystemExit) as raised:
        parser.parse_args(["--help-full"])
    assert raised.value.code == 0
    assert "Extended examples" in capsys.readouterr().out

    with pytest.raises(SystemExit) as raised:
        parser.parse_args(["--help"])
    assert raised.value.code == 0
    normal_out = capsys.readouterr().out
    assert "Brief help" in normal_out
    assert "Extended examples" not in normal_out

    with pytest.raises(SystemExit) as raised:
        parser.parse_args(["--count", "invalid", "--help-full"])
    assert raised.value.code == 2
    assert "invalid int value" in capsys.readouterr().err

    parsed = parser.parse_args(["--", "--help-full"])
    assert parsed.value == "--help-full"
    assert not hasattr(parsed, "help_full")

    monkeypatch.setattr(
        parser, "print_help", Mock(side_effect=RuntimeError("rendering"))
    )
    with pytest.raises(RuntimeError, match="rendering"):
        parser.parse_args(["--help-full"])
    assert parser.epilog == "Brief help"
