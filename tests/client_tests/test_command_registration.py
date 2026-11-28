from argparse import ArgumentParser
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.commands.agents_interpreter_commands import (
    AGENTS_INTERPRETER_COMMANDS,
)
from consortium.client.commands.core_commands import (
    CONNECTED_CORE_COMMANDS,
    DISCONNECTED_CORE_COMMANDS,
    UNIVERSAL_CORE_COMMANDS,
    ConnectedSessionCommand,
    DisconnectedSessionCommand,
)
from consortium.client.commands.core_commands.help import HelpCommand
from consortium.client.commands.generators_interpreter_commands import (
    GENERATORS_INTERPRETER_COMMANDS,
)
from consortium.client.commands.interact_agent_interpreter_commands import (
    INTERACT_AGENT_INTERPRETER_COMMANDS,
)
from consortium.client.commands.listeners_interpreter_commands import (
    LISTENERS_INTERPRETER_COMMANDS,
)
from consortium.client.commands.resource_management_commands import (
    RESOURCE_MANAGEMENT_COMMANDS,
)
from consortium.client.commands.use_agent_template_interpreter_commands import (
    USE_AGENT_TEMPLATE_INTERPRETER_COMMANDS,
)
from consortium.client.commands.use_listener_template_interpreter_commands import (
    USE_LISTENER_TEMPLATE_INTERPRETER_COMMANDS,
)
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.disconnected_interpreter import (
    DisconnectedInterpreter,
)
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.interpreters.use_agent_template_interpreter import (
    UseAgentTemplateInterpreter,
)
from consortium.client.interpreters.use_listener_template_interpreter import (
    UseListenerTemplateInterpreter,
)
from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseDisconnectedInterpreter,
)
from consortium.client.repl_interface.completion_store import CompletionStore

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _base_interpreter(commands):
    return BaseDisconnectedInterpreter(
        prompt="> ",
        commands=commands,
        repl_state=ReplState(),
    )


def _capability(name):
    return {"name": name, "description": f"Run {name}", "options": {}}


def _session(rest_api=None):
    rest_api = rest_api or SimpleNamespace()
    websockets_api = create_autospec(WebsocketsEventsAPI, instance=True)
    websockets_api.connected = False
    return SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=CompletionStore(rest_api, websockets_api),
    )


def _interaction(capability_names):
    return InteractAgentInterpreter(
        client_session=_session(
            rest_api=SimpleNamespace(
                task_agent_by_agent_id=AsyncMock(
                    return_value={"command": "help", "task_id": "task"}
                )
            )
        ),
        repl_state=ReplState(),
        agent={
            "agent_id": "agent",
            "name": "Agent",
            "agent_type": {
                "agent_capabilities": {
                    name: _capability(name) for name in capability_names
                }
            },
        },
    )


async def _run_input(interpreter, raw_input):
    parsed = interpreter.command_registry.parse_input_string(
        raw_input, interpreter.repl_state.aliases
    )
    return await interpreter.command_registry.dispatch(
        parsed, interpreter._build_command_context
    )


async def test_metadata_uses_the_actual_command_with_constructor_dependencies(capsys):
    constructions = []
    dependency = object()

    class DependencyCommand(BaseCommand[AnyContext]):
        name = "dependent"

        def __init__(self, service):
            constructions.append(service)
            self.service = service
            self.description = "Configured instance"
            super().__init__()

        def configure_parser(self, parser: ArgumentParser):
            assert self.service is dependency
            parser.add_argument("configured_value")

        async def run(self, context):
            assert self.service is dependency
            assert context.parsed_args.configured_value == "value"
            return ContinueSignal()

    assert not constructions
    command = DependencyCommand(dependency)
    interpreter = _base_interpreter([command, HelpCommand])

    assert constructions == [dependency]
    assert interpreter.commands["dependent"] is command
    assert command.description == "Configured instance"
    assert "usage: dependent" in command.summary
    assert "configured_value" in command.summary
    await _run_input(interpreter, "help dependent")
    assert "configured_value" in capsys.readouterr().out
    assert isinstance(
        await _run_input(interpreter, "dependent value"),
        ContinueSignal,
    )
    assert constructions == [dependency]


async def test_registration_and_removal_update_help_and_completion_together(capsys):
    interpreter = _base_interpreter([])

    interpreter.register_command(HelpCommand)

    assert isinstance(interpreter.commands["help"], HelpCommand)
    assert await _completion_names(interpreter) == {"help"}
    await _run_input(interpreter, "help help")
    assert "usage: help" in capsys.readouterr().out

    class DynamicCommand(BaseCommand[AnyContext]):
        name = "dynamic"
        description = "Added after construction"

        async def run(self, context):
            return ContinueSignal()

    interpreter.register_command(DynamicCommand)
    await _run_input(interpreter, "help dynamic")
    assert "Added after construction" in capsys.readouterr().out

    interpreter.unregister_command("dynamic")
    await _run_input(interpreter, "help dynamic")
    assert "Invalid command: dynamic" in capsys.readouterr().out

    interpreter.unregister_command("help")
    assert interpreter.commands == {}
    assert await _completion_names(interpreter) == set()


async def test_interpreter_skips_blank_input_and_returns_command_signal():
    class StopCommand(BaseCommand[AnyContext]):
        name = "stop"

        async def run(self, context):
            return ExitClientSignal()

    interpreter = BaseDisconnectedInterpreter(
        prompt="> ",
        commands=[StopCommand()],
        repl_state=ReplState(),
    )
    interpreter.prompt_reader.read_complete_input = AsyncMock(side_effect=["", "stop"])

    assert isinstance(await interpreter.run(), ExitClientSignal)
    assert interpreter.prompt_reader.read_complete_input.await_count == 2


async def test_capability_collisions_leave_builtin_commands_isolated(capsys):
    interpreter = _interaction(["help", "help_1"])
    original_help = interpreter.commands["help"]
    original_summary = original_help.summary
    await interpreter._register_agent_capability_commands()

    assert interpreter.commands["help"] is original_help
    assert original_help.name == "help"
    assert original_help.parser.prog == "help"
    assert original_help.summary == original_summary
    assert interpreter.commands["help_2"].name == "help_2"
    assert interpreter.commands["help_2"].parser.prog == "help_2"
    assert interpreter.commands["help_1"].name == "help_1"
    assert "usage: help_2" in interpreter.commands["help_2"].summary
    assert {"help", "help_1", "help_2"} <= await _completion_names(interpreter)

    capsys.readouterr()
    await _run_input(interpreter, "help help_2")
    assert "usage: help_2" in capsys.readouterr().out
    await _run_input(interpreter, "help_2 --help-full")
    output = capsys.readouterr().out
    assert "usage: help_2" in output
    assert "help_2 --<option>" in output

    await _run_input(interpreter, "help_2")
    interpreter.client_session.rest_api.task_agent_by_agent_id.assert_awaited_once_with(
        agent_id="agent", command="help", arguments={}
    )
    another_interpreter = _interaction([])
    assert another_interpreter.commands["help"] is not original_help
    assert another_interpreter.commands["help"].summary == original_summary
    assert "help_2" not in another_interpreter.commands
    assert original_help.summary == original_summary

    capsys.readouterr()
    await _run_input(another_interpreter, "help help_2")
    assert "Invalid command: help_2" in capsys.readouterr().out


async def test_register_command_accepts_command_class():
    interpreter = _base_interpreter([])

    interpreter.register_command(HelpCommand)

    assert isinstance(interpreter.commands["help"], HelpCommand)
    assert (
        interpreter.commands["help"]._command_registry is interpreter.command_registry
    )
    assert await _completion_names(interpreter) == {"help"}


def _build_interpreter(interpreter_type, repl_state=None):
    repl_state = repl_state if repl_state is not None else ReplState()
    if interpreter_type is DisconnectedInterpreter:
        return DisconnectedInterpreter(repl_state=repl_state)
    if interpreter_type is InteractAgentInterpreter:
        return InteractAgentInterpreter(
            client_session=_session(),
            repl_state=repl_state,
            agent={
                "agent_id": "agent",
                "name": "Agent",
                "agent_type": {"agent_capabilities": {}},
            },
        )
    if interpreter_type is UseAgentTemplateInterpreter:
        return UseAgentTemplateInterpreter(
            client_session=_session(),
            repl_state=repl_state,
            agent_template={
                "name": "template",
                "agent_template_id": "template",
                "options": {},
            },
        )
    if interpreter_type is UseListenerTemplateInterpreter:
        return UseListenerTemplateInterpreter(
            client_session=_session(),
            repl_state=repl_state,
            listener_template={
                "name": "template",
                "listener_template_id": "template",
                "options": {},
            },
        )
    return interpreter_type(
        client_session=_session(),
        repl_state=repl_state,
    )


@pytest.mark.parametrize(
    "interpreter_type",
    [
        DisconnectedInterpreter,
        HomeInterpreter,
        AgentsInterpreter,
        InteractAgentInterpreter,
        ListenersInterpreter,
        UseListenerTemplateInterpreter,
        GeneratorsInterpreter,
        UseAgentTemplateInterpreter,
    ],
)
async def test_interpreters_instantiate_commands_per_instance(interpreter_type):
    shared_state = ReplState()
    first = _build_interpreter(interpreter_type, repl_state=shared_state)
    second = _build_interpreter(interpreter_type, repl_state=shared_state)

    assert first.commands
    assert first.repl_state is shared_state
    assert second.repl_state is shared_state
    assert first.prompt_reader._history is shared_state.history
    assert second.prompt_reader._history is shared_state.history
    assert set(first.commands) == set(second.commands)
    for name in first.commands:
        assert isinstance(first.commands[name], BaseCommand)
        assert isinstance(second.commands[name], BaseCommand)
        assert first.commands[name] is not second.commands[name]
    assert first.commands["help"]._command_registry is first.command_registry
    assert second.commands["help"]._command_registry is second.command_registry

    original_description = second.commands["help"].description
    first.commands["help"].description = "Per-instance mutation"
    assert second.commands["help"].description == original_description


def test_command_packages_export_command_classes_not_singletons():
    command_groups = (
        UNIVERSAL_CORE_COMMANDS,
        CONNECTED_CORE_COMMANDS,
        DISCONNECTED_CORE_COMMANDS,
        RESOURCE_MANAGEMENT_COMMANDS,
        AGENTS_INTERPRETER_COMMANDS,
        GENERATORS_INTERPRETER_COMMANDS,
        INTERACT_AGENT_INTERPRETER_COMMANDS,
        LISTENERS_INTERPRETER_COMMANDS,
        USE_AGENT_TEMPLATE_INTERPRETER_COMMANDS,
        USE_LISTENER_TEMPLATE_INTERPRETER_COMMANDS,
        (ConnectedSessionCommand, DisconnectedSessionCommand),
    )
    for group in command_groups:
        assert group
        for command_cls in group:
            assert isinstance(command_cls, type)
            assert issubclass(command_cls, BaseCommand)


def test_disconnected_interpreter_registers_disconnected_core_commands():
    disconnected = _build_interpreter(DisconnectedInterpreter)

    assert isinstance(disconnected.commands["session"], DisconnectedSessionCommand)
    assert {
        "home",
        "agents",
        "generators",
        "listeners",
        "server",
        "user",
        "user_account",
    }.isdisjoint(disconnected.commands)

    home = _build_interpreter(HomeInterpreter)
    assert {"server", "user", "user_account"} <= set(home.commands)


async def test_repeated_registration_reuses_names_and_removes_old_capabilities():
    interpreter = _interaction(["help", "help_1"])
    await interpreter._register_agent_capability_commands()
    names = set(interpreter.commands)
    await interpreter._register_agent_capability_commands()
    assert set(interpreter.commands) == names

    interpreter.agent["agent_type"]["agent_capabilities"] = {
        "other": _capability("other")
    }
    await interpreter._register_agent_capability_commands()

    assert {"help_1", "help_2"}.isdisjoint(interpreter.commands)
    assert "other" in interpreter.commands
    assert {"help_1", "help_2"}.isdisjoint(await _completion_names(interpreter))


async def test_effective_invocation_name_reaches_command_context():
    interpreter = _interaction(["help"])
    await interpreter._register_agent_capability_commands()
    command = interpreter.commands["help_1"]
    command.run = AsyncMock(return_value=ContinueSignal())

    await _run_input(interpreter, "help_1")

    assert command.run.call_args.kwargs["context"].command == "help_1"


async def _completion_names(interpreter):
    return {
        completion.text
        async for completion in interpreter.completer.get_completions_async(
            Document(""), CompleteEvent(text_inserted=True)
        )
    }
