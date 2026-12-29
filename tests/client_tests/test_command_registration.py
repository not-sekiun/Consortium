import asyncio
import uuid
from argparse import ArgumentParser

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from consortium.api.models.agent_capability_models import AgentCapabilityModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.task_models import TaskModel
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
from consortium.client.commands.core_commands.exit import ExitCommand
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
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_model, wire_payload

pytestmark = pytest.mark.anyio

# Commands are registered, listed, completed and dispatched through running
# interpreters: input is typed at the real prompt, and connected interpreters talk to
# the in-memory server.


@pytest.fixture
async def session(client_sessions):
    return await connect_session(client_sessions)


def _base_interpreter(commands):
    return BaseDisconnectedInterpreter(
        prompt="> ",
        commands=commands,
        repl_state=ReplState(),
    )


def _capability(name):
    return {"name": name, "description": f"Run {name}", "options": {}}


def _interaction(session, capability_names):
    return InteractAgentInterpreter(
        client_session=session,
        repl_state=ReplState(),
        agent=wire_model(
            AgentModel,
            agent_id="agent",
            name="Agent",
            capabilities={name: _capability(name) for name in capability_names},
        ),
    )


# Types `lines` and then `exit` into a full run of the interpreter: entry, prompt,
# dispatch and exit. `exit` is registered for the run if the interpreter lacks it.
# `keyboard` is the function `typed_input` yields.
async def _type(keyboard, interpreter, *lines):
    added_exit = "exit" not in interpreter.commands
    if added_exit:
        interpreter.register_command(ExitCommand)
    try:
        keyboard(*lines, "exit")
        return await asyncio.wait_for(interpreter.run(), 5)
    finally:
        if added_exit:
            interpreter.unregister_command("exit")


def _accept_tasks(fake_server) -> None:
    fake_server.respond(
        "POST", "/agents/agent/tasks", body=wire_payload(TaskModel, command="help")
    )


def _tasked_commands(fake_server) -> list[str]:
    return [
        request["json"]["command"]
        for request in fake_server.bodies("POST", "/agents/agent/tasks")
    ]


async def test_metadata_uses_the_actual_command_with_constructor_dependencies(capsys):
    with typed_input() as keyboard:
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
                print("dependent ran")
                return ContinueSignal()

        command = DependencyCommand(dependency)
        interpreter = _base_interpreter([command, HelpCommand])

        assert constructions == [dependency]
        assert interpreter.commands["dependent"] is command
        assert "usage: dependent" in command.summary
        assert "configured_value" in command.summary
        await _type(keyboard, interpreter, "help dependent", "dependent value")
        output = capsys.readouterr().out
        assert "configured_value" in output
        assert "dependent ran" in output
        # Registering an instance never constructs another one.
        assert constructions == [dependency]


async def test_registration_and_removal_update_help_and_completion_together(capsys):
    with typed_input() as keyboard:
        interpreter = _base_interpreter([])

        interpreter.register_command(HelpCommand)

        assert isinstance(interpreter.commands["help"], HelpCommand)
        assert await _completion_names(interpreter) == {"help"}
        await _type(keyboard, interpreter, "help help")
        assert "usage: help" in capsys.readouterr().out

        class DynamicCommand(BaseCommand[AnyContext]):
            name = "dynamic"
            description = "Added after construction"

            async def run(self, context):
                return ContinueSignal()

        interpreter.register_command(DynamicCommand)
        await _type(keyboard, interpreter, "help dynamic")
        assert "Added after construction" in capsys.readouterr().out

        interpreter.unregister_command("dynamic")
        await _type(keyboard, interpreter, "help dynamic")
        assert "Invalid command: dynamic" in capsys.readouterr().out

        interpreter.unregister_command("help")
        assert interpreter.commands == {}
        assert await _completion_names(interpreter) == set()


async def test_interpreter_skips_blank_input_and_returns_command_signal(capsys):
    class StopCommand(BaseCommand[AnyContext]):
        name = "stop"

        async def run(self, context):
            return ExitClientSignal()

    interpreter = _base_interpreter([StopCommand()])

    with typed_input("", "   ", "\t", "stop"):
        assert isinstance(
            await asyncio.wait_for(interpreter.run(), 5), ExitClientSignal
        )
    # Blank lines are skipped silently rather than dispatched as commands.
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("has_channels", [True, False])
async def test_tasking_says_how_to_attach_to_the_channels_it_opened(
    session, fake_server, terminal, has_channels
):
    channels = {
        name: {
            "channel_id": str(uuid.uuid4()),
            "direction": direction,
            "content_type": "TEXT",
        }
        for name, direction in (("stdout", "OUTPUT"), ("stdin", "INPUT"))
    }
    task_id = str(uuid.uuid4())
    fake_server.respond(
        "POST",
        "/agents/agent/tasks",
        body=wire_payload(
            TaskModel,
            task_id=task_id,
            command="shell",
            channels=channels if has_channels else {},
        ),
    )
    with typed_input() as keyboard:
        await _type(keyboard, _interaction(session, ["shell"]), "shell")

    shown = " ".join(terminal.export_text().split())
    assert "Tasked agent 'Agent'" in shown
    assert (f"task attach {task_id}" in shown) is has_channels
    assert ("'stdin' (INPUT), 'stdout' (OUTPUT)" in shown) is has_channels


async def test_capability_collisions_leave_builtin_commands_isolated(
    session, fake_server, capsys
):
    _accept_tasks(fake_server)
    with typed_input() as keyboard:
        interpreter = _interaction(session, ["help", "help_1"])
        original_help = interpreter.commands["help"]
        original_summary = original_help.summary

        # Entering registers the agent's capabilities; `help` and `help_1` collide.
        await _type(
            keyboard, interpreter, "help help_2", "help_2 --help-full", "help_2"
        )

        output = capsys.readouterr().out
        assert "Tasked agent 'Agent'" in output
        assert "usage: help_2" in output
        assert "help_2 --<option>" in output
        assert interpreter.commands["help"] is original_help
        assert original_help.name == "help"
        assert original_help.parser.prog == "help"
        assert original_help.summary == original_summary
        assert interpreter.commands["help_2"].parser.prog == "help_2"
        assert interpreter.commands["help_1"].name == "help_1"
        assert {"help", "help_1", "help_2"} <= await _completion_names(interpreter)
        # The renamed capability still tasks the agent with its real name.
        assert _tasked_commands(fake_server) == ["help"]

        another_interpreter = _interaction(session, [])
        await _type(keyboard, another_interpreter, "help help_2")
        assert another_interpreter.commands["help"] is not original_help
        assert another_interpreter.commands["help"].summary == original_summary
        assert "help_2" not in another_interpreter.commands
        assert "Invalid command: help_2" in capsys.readouterr().out


def _build_interpreter(interpreter_type, session, repl_state=None):
    repl_state = repl_state if repl_state is not None else ReplState()
    if interpreter_type is DisconnectedInterpreter:
        return DisconnectedInterpreter(repl_state=repl_state)
    extra = {}
    if interpreter_type is InteractAgentInterpreter:
        extra["agent"] = wire_model(
            AgentModel,
            agent_id="agent",
            name="Agent",
            capabilities={},
        )
    elif interpreter_type is UseAgentTemplateInterpreter:
        extra["agent_template"] = AgentTemplateModel.model_validate(
            wire_payload(AgentTemplateModel, name="template")
        )
    elif interpreter_type is UseListenerTemplateInterpreter:
        extra["listener_template"] = ListenerTemplateModel.model_validate(
            wire_payload(ListenerTemplateModel, name="template")
        )
    return interpreter_type(client_session=session, repl_state=repl_state, **extra)


class _OnlyOnFirst(BaseCommand[AnyContext]):
    name = "only_on_first"
    description = "Registered on one interpreter only"

    async def run(self, context):
        return ContinueSignal()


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
async def test_interpreters_own_their_commands_but_share_state(
    session, capsys, interpreter_type
):
    with typed_input() as keyboard:
        shared_state = ReplState()
        first = _build_interpreter(interpreter_type, session, repl_state=shared_state)
        second = _build_interpreter(interpreter_type, session, repl_state=shared_state)

        assert first.commands
        assert set(first.commands) == set(second.commands)
        for name in first.commands:
            assert isinstance(first.commands[name], BaseCommand)
            assert first.commands[name] is not second.commands[name]
        first.commands["help"].description = "Per-instance mutation"
        assert second.commands["help"].description != "Per-instance mutation"

        # Each interpreter's `help` reads its own registry.
        first.register_command(_OnlyOnFirst)
        await _type(keyboard, first, "help only_on_first")
        assert "Registered on one interpreter only" in capsys.readouterr().out
        await _type(keyboard, second, "help only_on_first")
        assert "Invalid command: only_on_first" in capsys.readouterr().out

        # Input history belongs to the shared REPL state, not to either interpreter.
        assert "help only_on_first" in shared_state.history.get_strings()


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
    disconnected = DisconnectedInterpreter(repl_state=ReplState())

    assert isinstance(disconnected.commands["session"], DisconnectedSessionCommand)
    assert {
        "home",
        "agents",
        "generators",
        "listeners",
        "server",
        "remote_provider",
        "user",
        "user_account",
    }.isdisjoint(disconnected.commands)


async def test_home_interpreter_registers_server_and_user_commands(session):
    home = HomeInterpreter(client_session=session, repl_state=ReplState())
    assert {"server", "user", "user_account"} <= set(home.commands)


async def test_reentering_reuses_names_and_drops_capabilities_the_agent_lost(session):
    with typed_input() as keyboard:
        interpreter = _interaction(session, ["help", "help_1"])
        await _type(keyboard, interpreter)
        names = set(interpreter.commands)
        await _type(keyboard, interpreter)
        assert set(interpreter.commands) == names

        interpreter.agent.capabilities = {
            "other": wire_model(AgentCapabilityModel, **_capability("other"))
        }
        interpreter.agent.supported_capabilities = ["other"]
        await _type(keyboard, interpreter)

        assert {"help_1", "help_2"}.isdisjoint(interpreter.commands)
        assert "other" in interpreter.commands
        assert {"help_1", "help_2"}.isdisjoint(await _completion_names(interpreter))


async def test_a_renamed_capability_is_dispatched_under_its_invocation_name(
    session, fake_server, capsys
):
    _accept_tasks(fake_server)
    with typed_input() as keyboard:
        interpreter = _interaction(session, ["help"])

        await _type(keyboard, interpreter, "help_1")

        assert _tasked_commands(fake_server) == ["help"]
        assert "Tasked agent 'Agent'" in capsys.readouterr().out


async def _completion_names(interpreter):
    return {
        completion.text
        async for completion in interpreter.completer.get_completions_async(
            Document(""), CompleteEvent(text_inserted=True)
        )
    }
