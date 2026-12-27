import pytest

from consortium.api.models.agent_models import AgentModel
from consortium.api.models.task_models import TaskModel
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, eventually, running
from tests.client_tests.wire_payloads import wire_model, wire_payload

pytestmark = pytest.mark.anyio

# What a running interpreter prints when the server pushes an event.

_AGENT_ID = "agent-1"


def _build_interpreter(interpreter_type, session):
    extra = {}
    if interpreter_type is InteractAgentInterpreter:
        extra["agent"] = wire_model(AgentModel, agent_id=_AGENT_ID, capabilities={})
    return interpreter_type(client_session=session, repl_state=ReplState(), **extra)


async def _printed_line(capsys, text: str) -> str:
    output = ""

    async def find_line():
        nonlocal output
        output += capsys.readouterr().out
        return next((line for line in output.splitlines() if text in line), None)

    return await eventually(find_line)


# Interacting with an agent also announces that agent's task results.
_every_connected_prompt = pytest.mark.parametrize(
    "interpreter_type", [HomeInterpreter, AgentsInterpreter, InteractAgentInterpreter]
)


@_every_connected_prompt
async def test_runs_that_end_by_themselves_are_announced_at_every_connected_prompt(
    client_sessions, fake_server, capsys, interpreter_type
):
    session = await connect_session(client_sessions)
    socket = fake_server.sockets_of("operator")[0]

    async with running(_build_interpreter(interpreter_type, session)):
        for event_type, prefix in [
            ("LISTENER_COMPLETED", "[+]"),
            ("LISTENER_RUNTIME_ERRORED", "[-]"),
            ("LISTENER_FATAL", "[-]"),
            ("AGENT_GENERATOR_COMPLETED", "[+]"),
            ("AGENT_GENERATOR_RUNTIME_ERRORED", "[-]"),
            ("AGENT_GENERATOR_FATAL", "[-]"),
        ]:
            # The fake server sends the event type as the event's message.
            socket.push_event(event_type)
            assert prefix in await _printed_line(capsys, event_type)


@_every_connected_prompt
async def test_new_agents_are_announced_at_every_connected_prompt(
    client_sessions, fake_server, capsys, interpreter_type
):
    session = await connect_session(client_sessions)

    async with running(_build_interpreter(interpreter_type, session)):
        fake_server.sockets_of("operator")[0].push_event(
            "AGENT_REGISTERED", wire_payload(AgentModel, agent_id="new-agent")
        )
        await _printed_line(capsys, "new-agent")


async def test_interact_agent_interpreter_announces_its_agents_completed_tasks(
    client_sessions, fake_server, capsys
):
    session = await connect_session(client_sessions)
    task = wire_payload(
        TaskModel,
        event_log={"total_count": 1, "entries": [{"message": "task output"}]},
    )

    async with running(_build_interpreter(InteractAgentInterpreter, session)):
        fake_server.sockets_of("operator")[0].push_event(
            "AGENT_TASK_COMPLETED", {"agent_id": _AGENT_ID, "task": task}
        )
        await _printed_line(capsys, "task output")


@pytest.mark.parametrize(
    ("state", "prefix"),
    [
        ("SUCCEEDED", "[*]"),
        ("FAILED", "[-]"),
        ("ERRORED", "[-]"),
        ("CANCELLED", "[!]"),
    ],
)
async def test_how_a_task_ended_decides_how_it_is_announced(
    client_sessions, fake_server, capsys, state, prefix
):
    session = await connect_session(client_sessions)
    task = wire_payload(
        TaskModel,
        status={"state": state, "error": None},
        event_log={"total_count": 1, "entries": [{"message": "task output"}]},
    )

    async with running(_build_interpreter(InteractAgentInterpreter, session)):
        fake_server.sockets_of("operator")[0].push_event(
            "AGENT_TASK_COMPLETED", {"agent_id": _AGENT_ID, "task": task}
        )
        # The fake server sends the event type as the event's message.
        assert prefix in await _printed_line(capsys, "AGENT_TASK_COMPLETED")
