import asyncio

import aiohttp
import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.formatted_text import fragment_list_to_text, to_formatted_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import consortium.client.interpreters.agents_interpreter as agents_interpreter
from consortium.api.models.repository_models import AssetModel
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.models.alias_models import Alias
from consortium.client.models.interpreter_signal_models import (
    ExitClientSessionSignal,
    ExitClientSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
    BaseDisconnectedInterpreter,
)
from tests.client_tests.conftest import build_client, connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# How the client recovers when the server misbehaves, driven through the real
# interpreters and Client against the in-memory server. Each scenario is triggered from
# the server side: a malformed body (protocol error), a dropped connection, an
# operation error, or a revoked session (401).

_MALFORMED = ValueError("not JSON")
_DROPPED = aiohttp.ClientConnectionError("connection reset")


def _break_route(fake_server, method: str, path: str, failure: str) -> None:
    if failure == "malformed":
        fake_server.respond(method, path, 200, _MALFORMED)
    elif failure == "dropped":
        fake_server.refuse(method, path, _DROPPED)
    elif failure == "unavailable":
        fake_server.fail(method, path, 503, "UNAVAILABLE", "Try later")
    elif failure == "revoked":
        fake_server.fail(method, path, 401, "UNAUTHORIZED", "Session revoked")
    else:
        raise AssertionError(failure)


def _command_interpreter(session) -> BaseConnectedInterpreter:
    # Connected interpreters always carry the resource commands, so `asset list` is
    # available without registering anything; `exit` ends the run.
    return BaseConnectedInterpreter(
        prompt="> ",
        commands=[ExitCommand],
        client_session=session,
        repl_state=ReplState(),
    )


@pytest.mark.parametrize("failure", ["malformed", "unavailable"])
async def test_a_failed_command_returns_to_the_prompt(
    client_sessions, fake_server, failure
):
    session = await connect_session(client_sessions)
    _break_route(fake_server, "GET", "/assets", failure)

    # Reaching `exit` proves the interpreter went back to the prompt after the error.
    with typed_input("asset list", "exit"):
        signal = await asyncio.wait_for(_command_interpreter(session).run(), 5)

    assert isinstance(signal, ExitClientSignal)
    assert client_sessions.get_all() == [session]
    assert session.connected


@pytest.mark.parametrize("failure", ["dropped", "revoked"])
async def test_a_lost_or_revoked_session_is_removed_and_left(
    client_sessions, fake_server, failure
):
    session = await connect_session(client_sessions)
    _break_route(fake_server, "GET", "/assets", failure)

    with typed_input("asset list"):
        signal = await asyncio.wait_for(_command_interpreter(session).run(), 5)

    assert isinstance(signal, ExitClientSessionSignal)
    assert client_sessions.get_all() == []
    assert not session.connected


@pytest.mark.parametrize("failure", ["malformed", "unavailable", "revoked"])
async def test_an_interpreter_that_fails_to_enter_returns_without_prompting(
    client_sessions, fake_server, failure
):
    session = await connect_session(client_sessions)
    # Entering the agents interpreter lists the agents.
    _break_route(fake_server, "GET", "/agents", failure)
    interpreter = AgentsInterpreter(client_session=session, repl_state=ReplState())

    # Nothing is typed: a prompt would block until the timeout.
    with typed_input():
        signal = await asyncio.wait_for(interpreter.run(), 5)

    assert isinstance(signal, ExitClientSessionSignal)
    # Only a revoked session is dropped; other entry errors keep it for a retry.
    assert (client_sessions.get_all() == []) is (failure == "revoked")


@pytest.mark.parametrize(
    ("interpreter_type", "refused", "missing", "other_list"),
    [
        (AgentsInterpreter, "/agents", "agents", None),
        (ListenersInterpreter, "/listeners", "listeners", "Listener Templates"),
        (
            ListenersInterpreter,
            "/listener-templates",
            "listener templates",
            "Listeners",
        ),
        (
            GeneratorsInterpreter,
            "/agent-generators",
            "agent generators",
            "Agent Templates",
        ),
        (
            GeneratorsInterpreter,
            "/agent-templates",
            "agent templates",
            "Agent Generators",
        ),
    ],
)
async def test_entering_leaves_out_only_the_lists_without_permission(
    client_sessions,
    fake_server,
    terminal,
    interpreter_type,
    refused,
    missing,
    other_list,
):
    session = await connect_session(client_sessions)
    fake_server.fail("GET", refused, 403, "FORBIDDEN_ERROR", "No permission")
    interpreter = interpreter_type(client_session=session, repl_state=ReplState())

    # Reaching `exit` proves the interpreter was entered.
    with typed_input("exit"):
        signal = await asyncio.wait_for(interpreter.run(), 5)

    assert isinstance(signal, ExitClientSignal)
    shown = terminal.export_text()
    assert f"permission to list {missing}." in shown
    if other_list is not None:
        assert other_list in shown


@pytest.mark.parametrize(
    ("failure", "reported"), [("drop", "lost"), ("revoke", "revoked")]
)
async def test_a_closed_events_websocket_says_why_and_removes_the_session(
    client_sessions, fake_server, capsys, failure, reported
):
    session = await connect_session(client_sessions)

    with typed_input():
        run = asyncio.create_task(_command_interpreter(session).run())
        await asyncio.sleep(0)
        if failure == "revoke":
            fake_server.fail("GET", "/users/me", 401, "UNAUTHORIZED_ERROR", "Ended")
        getattr(fake_server.sockets_of("operator")[0], failure)()
        signal = await asyncio.wait_for(run, 5)

    assert isinstance(signal, ExitClientSessionSignal)
    assert client_sessions.get_all() == []
    output = capsys.readouterr().out
    assert reported in output
    # The websockets framing detail stays out of what the operator reads.
    assert "close frame" not in output and "1008" not in output


def test_bottom_toolbars_reflect_connected_and_disconnected_modes():
    # The toolbar is only rendered into the terminal, so there is no public accessor
    # for its text; the callback the prompt renders from is the narrowest seam.
    session = type(
        "Session",
        (),
        {
            "remote_host": "localhost",
            "remote_port": 9999,
            "username": "operator",
            "name": "<lab>",
            "client_session_id": "0660b60a-34e4-4587-9afa-995e29689f82",
        },
    )()
    connected = BaseConnectedInterpreter(
        prompt="> ", commands=[], client_session=session, repl_state=ReplState()
    )
    disconnected = BaseDisconnectedInterpreter(
        prompt="> ", commands=[], repl_state=ReplState()
    )

    connected_text = fragment_list_to_text(
        to_formatted_text(connected._get_bottom_toolbar())
    )
    assert "CONNECTED" in connected_text
    server = connected_text.index("operator@localhost:9999")
    session_shown = "'<lab>': 0660b60a-34e4-4587-9afa-995e29689f82"
    assert server < connected_text.index(session_shown)
    assert "DISCONNECTED" in disconnected._get_bottom_toolbar().value


@pytest.fixture
def client(alias_file):
    return build_client(username="operator", password="operator-password")


@pytest.mark.parametrize("failure", ["malformed", "dropped", "unavailable"])
async def test_a_failed_startup_login_falls_back_to_the_disconnected_prompt(
    client_sessions, fake_server, client, capsys, failure
):
    _break_route(fake_server, "POST", "/login", failure)

    # The disconnected interpreter is what reads `exit` here.
    with typed_input("exit"):
        await asyncio.wait_for(client.run(), 10)

    assert client_sessions.get_all() == []
    assert "'operator'" in capsys.readouterr().out


async def test_a_startup_banner_failure_does_not_abort_the_client(
    client_sessions, fake_server, client, capsys
):
    _break_route(fake_server, "GET", "/server/release", "malformed")

    with typed_input("exit"):
        await asyncio.wait_for(client.run(), 10)

    # The client went on to the connected prompt, then logged out on exit.
    assert fake_server.calls("POST", "/logout", user="operator") == 1
    assert "RestAPIProtocolError" in capsys.readouterr().out


async def test_an_unexpected_error_still_disconnects_every_session(
    client_sessions, fake_server, client, monkeypatch
):
    other = await connect_session(client_sessions, "other")
    fake_server.fail(
        "POST", "/logout", 503, "UNAVAILABLE", "Logout failed", user="other"
    )

    # A listing the client fails to display is a bug, not a REST error: it propagates.
    def broken_display(all_agents, full_id):
        raise KeyError("bug")

    monkeypatch.setattr(agents_interpreter, "display_all_agents", broken_display)

    with typed_input("agents"), pytest.raises(KeyError):
        await asyncio.wait_for(client.run(), 10)

    assert client_sessions.get_all() == []
    assert not other.connected
    assert fake_server.calls("POST", "/logout", user="operator") == 1


async def test_a_file_that_cannot_be_written_ends_only_the_command(
    client_sessions, fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    session = await connect_session(client_sessions)
    asset = wire_payload(AssetModel, name="a.bin", is_directory=False)
    path = f"/assets/{asset['resource_id']}"
    fake_server.respond("GET", path, 200, asset)

    async def content():
        yield b"data"

    fake_server.respond("GET", f"/assets/{asset['resource_id']}/download", 200, content)
    command = f"asset download {asset['resource_id']} -o missing/a.bin"
    with typed_input(command, "exit"):
        signal = await asyncio.wait_for(_command_interpreter(session).run(), 5)

    assert isinstance(signal, ExitClientSignal)
    assert session.connected
    assert "FileNotFoundError" in capsys.readouterr().out


async def test_an_alias_from_a_file_with_an_open_quote_ends_only_the_command(
    client_sessions, capsys
):
    session = await connect_session(client_sessions)
    interpreter = _command_interpreter(session)
    interpreter.repl_state.aliases["broken"] = Alias(
        command="asset 'list", is_global=False, source="aliases.json"
    )
    with typed_input("broken", "exit"):
        signal = await asyncio.wait_for(interpreter.run(), 5)

    assert isinstance(signal, ExitClientSignal)
    assert "UnclosedQuotesError" in capsys.readouterr().out


async def test_ctrl_d_exits_the_client():
    interpreter = BaseDisconnectedInterpreter(
        prompt="> ", commands=[], repl_state=ReplState()
    )
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("\x04")
        signal = await asyncio.wait_for(interpreter.run(), 5)
    assert isinstance(signal, ExitClientSignal)


async def test_session_info_leaves_only_the_current_session_when_it_has_ended(
    client_sessions, fake_server, capsys
):
    ended = await connect_session(client_sessions, "ended")
    current = await connect_session(client_sessions, "current")
    fake_server.fail(
        "GET", "/users/me", 401, "UNAUTHORIZED_ERROR", "Logged out", user="ended"
    )

    # Another session's end says nothing about the current one.
    with typed_input(f"session info {ended.client_session_id}", "exit"):
        interpreter = HomeInterpreter(client_session=current, repl_state=ReplState())
        signal = await asyncio.wait_for(interpreter.run(), 5)
    assert isinstance(signal, ExitClientSignal)
    assert current in client_sessions.get_all()

    with typed_input("session info"):
        interpreter = HomeInterpreter(client_session=ended, repl_state=ReplState())
        signal = await asyncio.wait_for(interpreter.run(), 5)
    assert isinstance(signal, ExitClientSessionSignal)
    assert client_sessions.get_all() == [current]
    assert capsys.readouterr().out.count("remotely revoked") == 1
