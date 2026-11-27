from argparse import Namespace
from collections import deque
from types import SimpleNamespace

import pytest

from consortium.client.client_session import ClientSession
from consortium.client.commands.core_commands.rc import RcCommand
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.interpreters.use_agent_template_interpreter import (
    UseAgentTemplateInterpreter,
)
from consortium.client.interpreters.use_listener_template_interpreter import (
    UseListenerTemplateInterpreter,
)
from consortium.client.models.alias_models import Alias
from consortium.client.models.context_models import (
    DisconnectedContext,
    InteractAgentContext,
    UseAgentTemplateContext,
    UseListenerTemplateContext,
)
from consortium.client.models.interpreter_signal_models import (
    SwitchInteractAgentInterpreterSignal,
    SwitchUseAgentTemplateInterpreterSignal,
    SwitchUseListenerTemplateInterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.parser import ParsedCommand


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    ("context_type", "details"),
    [
        (DisconnectedContext, {}),
        (UseAgentTemplateContext, {"agent_template": {"name": "template"}}),
        (
            UseListenerTemplateContext,
            {"listener_template": {"name": "template"}},
        ),
        (InteractAgentContext, {"agent": {"name": "agent"}}),
    ],
)
def test_command_context_preserves_repl_state_and_focus_references(
    context_type, details
):
    aliases = {}
    resource_commands = deque()
    repl_state = ReplState(aliases=aliases, resource_commands=resource_commands)
    extra = (
        {"client_session": object.__new__(ClientSession), **details}
        if context_type is not DisconnectedContext
        else {}
    )
    command_context = context_type(
        command="alias",
        arguments=[],
        parsed_args=Namespace(),
        raw_input="alias load",
        repl_state=repl_state,
        **extra,
    )

    command_context.repl_state.aliases["help"] = Alias(command="help", is_global=False)
    command_context.repl_state.resource_commands.append("help")

    assert command_context.repl_state is repl_state
    assert repl_state.aliases is aliases
    assert aliases["help"].command == "help"
    assert repl_state.resource_commands is resource_commands
    assert list(resource_commands) == ["help"]
    for name, value in details.items():
        assert getattr(command_context, name) is value


def test_default_repl_state_is_not_shared():
    first = ReplState()
    second = ReplState()

    first.aliases["help"] = Alias(command="help", is_global=False)
    first.resource_commands.append("help")
    first.history.append_string("help")

    assert second.aliases == {}
    assert not second.resource_commands
    assert first.history is not second.history
    assert second.history.get_strings() == []


@pytest.mark.parametrize(
    ("signal_type", "interpreter_type", "context_type", "field_name", "resource"),
    [
        (
            SwitchUseAgentTemplateInterpreterSignal,
            UseAgentTemplateInterpreter,
            UseAgentTemplateContext,
            "agent_template",
            {"name": "original", "agent_template_id": "tpl-1", "options": {}},
        ),
        (
            SwitchUseListenerTemplateInterpreterSignal,
            UseListenerTemplateInterpreter,
            UseListenerTemplateContext,
            "listener_template",
            {"name": "original", "listener_template_id": "tpl-1", "options": {}},
        ),
        (
            SwitchInteractAgentInterpreterSignal,
            InteractAgentInterpreter,
            InteractAgentContext,
            "agent",
            {
                "name": "original",
                "agent_id": "agent-1",
                "agent_type": {"agent_capabilities": {}},
            },
        ),
    ],
)
def test_focused_interpreters_build_typed_contexts_preserving_resource_reference(
    signal_type, interpreter_type, context_type, field_name, resource
):
    signal = signal_type(**{field_name: resource})
    session = SimpleNamespace(completion_store=None)
    repl_state = ReplState()
    interpreter = interpreter_type(
        client_session=session,
        repl_state=repl_state,
        **{field_name: getattr(signal, field_name)},
    )
    command_context = interpreter._build_command_context(
        ParsedCommand(command="help", arguments=[], raw_input="help"),
        Namespace(),
    )

    resource["name"] = "updated"

    assert isinstance(command_context, context_type)
    assert command_context.client_session is session
    assert command_context.repl_state is repl_state
    assert getattr(signal, field_name) is resource
    assert getattr(command_context, field_name) is resource
    assert getattr(command_context, field_name)["name"] == "updated"


@pytest.mark.anyio
async def test_rc_command_queues_commands_onto_shared_repl_state(tmp_path):
    rc_file = tmp_path / "commands.rc"
    rc_file.write_text("# comment\nhelp\n\nagents\n", encoding="utf-8")
    repl_state = ReplState()
    command = RcCommand()
    context = DisconnectedContext(
        command="rc",
        arguments=[str(rc_file)],
        parsed_args=command.parse_arguments([str(rc_file)]),
        raw_input=f"rc {rc_file}",
        repl_state=repl_state,
    )

    await command.run(context)

    assert list(repl_state.resource_commands) == ["help", "agents"]
