from argparse import ArgumentParser
from unittest.mock import AsyncMock, Mock

import pytest

from consortium.client.models.alias_models import Alias
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.command_registry import CommandRegistry

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _Command(BaseCommand):
    name = "inspect"
    description = "Inspect a value"
    group = "Test Commands"
    autocompletes = {
        Autocomplete.COMMANDS: None,
        "target": Autocomplete.AGENT_ID,
    }

    def configure_parser(self, parser: ArgumentParser):
        parser.add_argument("value", type=int)

    async def run(self, context):
        return ContinueSignal()


async def test_register_and_unregister_keep_commands_and_completions_in_sync():
    registry = CommandRegistry()
    command = _Command()

    registry.register(command)

    assert isinstance(registry.commands, dict)
    assert registry.commands == {"inspect": command}
    assert registry.get_autocompletes_root() == {
        "inspect": {
            Autocomplete.COMMANDS: None,
            "target": {Autocomplete.AGENT_ID: None},
        }
    }

    registry.unregister("inspect")
    assert registry.commands == {}
    assert registry.get_autocompletes_root() == {}
    with pytest.raises(KeyError):
        registry.unregister("inspect")


async def test_replacing_command_updates_existing_dict_in_place():
    original = _Command()
    registry = CommandRegistry([original])
    commands = registry.commands

    replacement = _Command()
    replacement.description = "Replacement description"
    registry.register(replacement)

    assert commands is registry.commands
    assert commands["inspect"] is replacement
    assert commands["inspect"].description == "Replacement description"


async def test_parse_input_string_and_dispatch_builds_context_and_runs_command():
    command = _Command()
    command.run = AsyncMock(return_value=ContinueSignal())
    registry = CommandRegistry([command])
    factory = Mock(return_value=object())

    parsed_command = registry.parse_input_string(
        "short '42'", {"short": Alias(command="inspect", is_global=False)}
    )
    signal = await registry.dispatch(parsed_command, factory)

    assert isinstance(signal, ContinueSignal)
    dispatched_command, parsed_args = factory.call_args.args
    assert dispatched_command is parsed_command
    assert dispatched_command.command == "inspect"
    assert dispatched_command.arguments == ["42"]
    assert dispatched_command.raw_input == "short '42'"
    assert parsed_args.value == 42
    command.run.assert_awaited_once_with(context=factory.return_value)


async def test_parse_input_string_without_aliases():
    parsed = CommandRegistry.parse_input_string("inspect '42'")

    assert parsed.command == "inspect"
    assert parsed.arguments == ["42"]
    assert parsed.raw_input == "inspect '42'"


async def test_unknown_command_does_not_build_context(capsys):
    registry = CommandRegistry()
    factory = Mock()

    parsed = registry.parse_input_string("missing")
    signal = await registry.dispatch(parsed, factory)

    assert isinstance(signal, ContinueSignal)
    factory.assert_not_called()
    assert "Command 'missing' not found" in capsys.readouterr().out


@pytest.mark.parametrize("arguments", ["--help", "", "invalid", "42 --unknown"])
async def test_argparse_exit_does_not_build_context_or_execute(arguments):
    command = _Command()
    command.run = AsyncMock()
    registry = CommandRegistry([command])
    factory = Mock()

    parsed = registry.parse_input_string(f"inspect {arguments}")
    signal = await registry.dispatch(parsed, factory)

    assert isinstance(signal, ContinueSignal)
    factory.assert_not_called()
    command.run.assert_not_awaited()


async def test_execution_exit_propagates():
    command = _Command()
    command.run = AsyncMock(side_effect=SystemExit(7))
    registry = CommandRegistry([command])

    with pytest.raises(SystemExit) as raised:
        await registry.dispatch(registry.parse_input_string("inspect 42"), Mock())

    assert raised.value.code == 7


async def test_register_instantiates_command_classes_per_registry():
    first = CommandRegistry([_Command])
    second = CommandRegistry([_Command])

    assert isinstance(first.commands["inspect"], _Command)
    assert isinstance(second.commands["inspect"], _Command)
    assert first.commands["inspect"] is not second.commands["inspect"]
    assert first.commands["inspect"].name == "inspect"

    previous = first.commands["inspect"]
    first.register(_Command)
    assert isinstance(first.commands["inspect"], _Command)
    assert first.commands["inspect"] is not previous


async def test_register_passes_registry_to_from_registry():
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


@pytest.mark.parametrize("invalid", [object, "inspect", 123])
async def test_register_rejects_non_command_specs(invalid):
    registry = CommandRegistry()

    with pytest.raises(TypeError):
        registry.register(invalid)
