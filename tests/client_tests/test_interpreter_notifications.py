import pytest
from websockets import InvalidStatus
from websockets.datastructures import Headers
from websockets.http11 import Response

from consortium.api.exceptions import WebsocketsAPIFailedToObtainTicketError
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.task_models import TaskModel
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.interpreter_signal_models import ExitClientSignal
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.completions import completions_for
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
            "TASK_COMPLETED", {"agent_id": _AGENT_ID, "task": task}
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
            "TASK_COMPLETED", {"agent_id": _AGENT_ID, "task": task}
        )
        # The fake server sends the event type as the event's message.
        assert prefix in await _printed_line(capsys, "TASK_COMPLETED")


async def test_events_the_role_cannot_read_leave_the_others_working(
    client_sessions, fake_server, capsys
):
    fake_server.forbidden_events = frozenset({"LISTENER_COMPLETED", "ASSET_CREATED"})
    session = await connect_session(client_sessions)
    socket = fake_server.sockets_of("operator")[0]

    async with running(_build_interpreter(HomeInterpreter, session)):
        socket.push_event("AGENT_GENERATOR_COMPLETED")
        await _printed_line(capsys, "AGENT_GENERATOR_COMPLETED")

    # Leaving the interpreter keeps the subscriptions that tab completion uses.
    subscribed = socket.subscribed_events()
    assert "AGENT_GENERATOR_COMPLETED" not in subscribed
    assert "ASSET_DELETED" in subscribed


async def test_interacting_without_permission_to_read_tasks_says_so(
    client_sessions, fake_server, capsys
):
    fake_server.forbidden_events = frozenset({"TASK_COMPLETED"})
    session = await connect_session(client_sessions)

    async with running(_build_interpreter(InteractAgentInterpreter, session)):
        await _printed_line(capsys, "READ_TASK")
        fake_server.sockets_of("operator")[0].push_event("LISTENER_COMPLETED")
        await _printed_line(capsys, "LISTENER_COMPLETED")


# A role with neither websocket permission gets no ticket. One that may only use channels
# gets a ticket, and the events websocket refuses it.
@pytest.mark.parametrize("refused_at", ["ticket", "handshake"])
async def test_a_role_without_the_events_websocket_gets_a_session_without_live_updates(
    client_sessions, fake_server, capsys, refused_at
):
    if refused_at == "ticket":
        error = {"code": "FORBIDDEN_ERROR", "message": "Forbidden", "detail": None}
        fake_server.respond("POST", "/ws/tickets", status=403, body={"error": error})
    else:
        fake_server.socket_open_error = InvalidStatus(
            Response(status_code=403, reason_phrase="", headers=Headers())
        )

    session = await connect_session(client_sessions)
    assert "USE_EVENTS_WEBSOCKET" in " ".join(capsys.readouterr().out.split())

    fake_server.respond(
        "GET", "/agents", body=[wire_payload(AgentModel, agent_id="agent-1")]
    )
    interpreter = _build_interpreter(InteractAgentInterpreter, session)
    async with running(interpreter) as outcome:
        assert await completions_for(interpreter, "info ") == {"agent-1"}
        fake_server.respond("GET", "/agents", body=[])
        assert await completions_for(interpreter, "info ") == set()

    assert isinstance(outcome.signal, ExitClientSignal)


async def test_an_events_connection_that_fails_for_another_reason_stops_the_login(
    client_sessions, fake_server
):
    error = {"code": "SERVICE_UNAVAILABLE_ERROR", "message": "Busy", "detail": None}
    fake_server.respond("POST", "/ws/tickets", status=503, body={"error": error})

    with pytest.raises(WebsocketsAPIFailedToObtainTicketError):
        await connect_session(client_sessions)


async def test_a_permission_change_updates_what_is_announced(
    client_sessions, fake_server, capsys
):
    session = await connect_session(client_sessions)
    socket = fake_server.sockets_of("operator")[0]
    task = wire_payload(
        TaskModel,
        event_log={"total_count": 1, "entries": [{"message": "task output"}]},
    )

    async with running(_build_interpreter(InteractAgentInterpreter, session)):
        socket.forbidden_events = frozenset({"TASK_COMPLETED"})
        socket.push_event("USER_UPDATED")
        await _printed_line(capsys, "READ_TASK")

        # Another change that leaves the task results as they were says nothing.
        socket.push_event("USER_UPDATED")
        socket.push_event("LISTENER_COMPLETED")
        assert "Task results" not in await _printed_line(capsys, "LISTENER_COMPLETED")

        socket.forbidden_events = frozenset()
        socket.push_event("USER_UPDATED")
        await _printed_line(capsys, "Task results will now be shown")
        socket.push_event("TASK_COMPLETED", {"agent_id": _AGENT_ID, "task": task})
        await _printed_line(capsys, "task output")


async def test_losing_only_the_events_websocket_keeps_the_session(
    client_sessions, fake_server, capsys
):
    session = await connect_session(client_sessions)
    interpreter = _build_interpreter(InteractAgentInterpreter, session)

    async with running(interpreter) as outcome:
        assert await completions_for(interpreter, "info ") == set()
        fake_server.sockets_of("operator")[0].revoke()
        await _printed_line(capsys, "Live updates are off")

        fake_server.respond(
            "GET", "/agents", body=[wire_payload(AgentModel, agent_id="agent-1")]
        )
        assert await completions_for(interpreter, "info ") == {"agent-1"}
        fake_server.respond("GET", "/agents", body=[])
        assert await completions_for(interpreter, "info ") == set()

    assert isinstance(outcome.signal, ExitClientSignal)
    assert client_sessions.get_all() == [session]
    # The next prompt does not repeat the warning.
    capsys.readouterr()
    async with running(_build_interpreter(HomeInterpreter, session)):
        pass
    assert "Live updates" not in capsys.readouterr().out
