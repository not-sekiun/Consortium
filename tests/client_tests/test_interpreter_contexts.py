import asyncio
from pathlib import Path

import pytest

from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.commands.core_commands.rc import RcCommand
from consortium.client.interpreters.disconnected_interpreter import (
    DisconnectedInterpreter,
)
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
    AnyContext,
    DisconnectedContext,
    InteractAgentContext,
    UseAgentTemplateContext,
    UseListenerTemplateContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_command import BaseCommand
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_model, wire_payload

pytestmark = pytest.mark.anyio


class _RecordContext(BaseCommand[AnyContext]):
    # Records the context it is dispatched with. The first time, it changes the REPL
    # state through the context, as alias and rc commands do.
    name = "record"

    def __init__(self, seen: list) -> None:
        super().__init__()
        self._seen = seen

    async def run(self, context: AnyContext) -> InterpreterSignal:
        self._seen.append(context)
        if len(self._seen) == 1:
            context.repl_state.aliases["shortcut"] = Alias(
                command="help", is_global=False, source=Path("aliases.json")
            )
            context.repl_state.resource_commands.append("record")
        return ContinueSignal()


@pytest.mark.parametrize(
    ("interpreter_type", "context_type", "field_name", "resource"),
    [
        (DisconnectedInterpreter, DisconnectedContext, None, None),
        (
            UseAgentTemplateInterpreter,
            UseAgentTemplateContext,
            "agent_template",
            AgentTemplateModel.model_validate(
                wire_payload(AgentTemplateModel, name="original")
            ),
        ),
        (
            UseListenerTemplateInterpreter,
            UseListenerTemplateContext,
            "listener_template",
            ListenerTemplateModel.model_validate(
                wire_payload(ListenerTemplateModel, name="original")
            ),
        ),
        (
            InteractAgentInterpreter,
            InteractAgentContext,
            "agent",
            wire_model(
                AgentModel,
                name="original",
                agent_id="agent-1",
                agent_type={"agent_capabilities": {}},
            ),
        ),
    ],
)
async def test_commands_receive_the_interpreters_state_and_focused_resource(
    client_sessions, interpreter_type, context_type, field_name, resource
):
    repl_state = ReplState()
    if interpreter_type is DisconnectedInterpreter:
        interpreter = DisconnectedInterpreter(repl_state=repl_state)
    else:
        session = await connect_session(client_sessions)
        interpreter = interpreter_type(
            client_session=session, repl_state=repl_state, **{field_name: resource}
        )
    seen: list = []
    interpreter.register_command(_RecordContext(seen))
    if "exit" not in interpreter.commands:
        interpreter.register_command(ExitCommand)

    with typed_input("record", "exit"):
        await asyncio.wait_for(interpreter.run(), 5)

    # The command queued a second `record` on the REPL state; the interpreter ran it,
    # so the state the command changed is the interpreter's own.
    assert len(seen) == 2
    assert repl_state.aliases["shortcut"].command == "help"
    context = seen[0]
    assert isinstance(context, context_type)
    assert context.command == "record"
    if field_name is not None:
        assert context.client_session is session
        # The command sees the interpreter's own state for its resource, not a copy.
        assert getattr(context, field_name) is getattr(interpreter, field_name)


def test_default_repl_state_is_not_shared():
    first = ReplState()
    second = ReplState()

    first.aliases["help"] = Alias(
        command="help", is_global=False, source=Path("aliases.json")
    )
    first.resource_commands.append("help")
    first.history.append_string("help")

    assert second.aliases == {}
    assert not second.resource_commands
    assert first.history is not second.history
    assert second.history.get_strings() == []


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
