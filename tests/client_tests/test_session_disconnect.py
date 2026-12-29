import asyncio
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from consortium.client.commands.core_commands.client_session import (
    ConnectedSessionCommand,
    DisconnectedSessionCommand,
)
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.models.context_models import (
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    ExitClientSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_interpreter import BaseConnectedInterpreter
from consortium.client.ui.formatters import format_datetime_as_human_readable_str
from tests.client_tests.conftest import build_client, connect_session, typed_input

pytestmark = pytest.mark.anyio

# Every test here runs the real client stack against the in-memory server, and
# checks the outcome a user or the server would see: which sessions remain, whether
# each one logged out, and whether its HTTP session and websocket were closed.

_LOGOUT_UNAVAILABLE = "Logout unavailable"


def _fail_logout_for(fake_server, user: str) -> None:
    fake_server.fail(
        "POST", "/logout", 503, "UNAVAILABLE", _LOGOUT_UNAVAILABLE, user=user
    )


def _assert_torn_down(session, fake_server, user: str) -> None:
    assert not session.connected
    assert not session.websockets_api.connected
    assert not session.rest_api.logged_in
    assert fake_server.calls("POST", "/logout", user=user) == 1
    assert all(http.closed for http in fake_server.http_sessions_of(user))
    assert all(socket.closed for socket in fake_server.sockets_of(user))


def _assert_untouched(session, fake_server, user: str) -> None:
    assert session.connected
    assert fake_server.calls("POST", "/logout", user=user) == 0
    assert not any(http.closed for http in fake_server.http_sessions_of(user))
    assert not any(socket.closed for socket in fake_server.sockets_of(user))


def _connected_interpreter(session, *commands) -> BaseConnectedInterpreter:
    return BaseConnectedInterpreter(
        prompt="> ",
        commands=list(commands),
        client_session=session,
        repl_state=ReplState(),
    )


@pytest.mark.parametrize("context_type", ["current", "other", "disconnected"])
@pytest.mark.parametrize("logout_fails", [False, True])
async def test_disconnect_tears_the_target_down_and_selects_the_correct_signal(
    client_sessions, fake_server, capsys, context_type, logout_fails
):
    target = await connect_session(client_sessions, "target")
    if logout_fails:
        _fail_logout_for(fake_server, "target")
    command = (
        DisconnectedSessionCommand()
        if context_type == "disconnected"
        else ConnectedSessionCommand()
    )
    arguments = ["disconnect"]
    if context_type != "current":
        arguments.append(str(target.client_session_id))
    context_args = {
        "command": "session",
        "arguments": arguments,
        "raw_input": "session " + " ".join(arguments),
        "parsed_args": command.parse_arguments(arguments),
        "repl_state": ReplState(),
    }
    current = None
    if context_type == "disconnected":
        context = DisconnectedContext(**context_args)
    else:
        current = (
            target
            if context_type == "current"
            else await connect_session(client_sessions, "current")
        )
        context = ConnectedContext(client_session=current, **context_args)

    signal = await command.run(context)

    # Only disconnecting the session the interpreter is running on leaves it.
    expected_signal = (
        ExitClientSessionSignal if context_type == "current" else ContinueSignal
    )
    assert isinstance(signal, expected_signal)
    # A failed logout still removes and tears down the local session.
    _assert_torn_down(target, fake_server, "target")
    if context_type == "other":
        assert client_sessions.get_all() == [current]
        _assert_untouched(current, fake_server, "current")
    else:
        assert client_sessions.get_all() == []
    assert (_LOGOUT_UNAVAILABLE in capsys.readouterr().out) is logout_fails


async def test_disconnecting_the_current_session_leaves_the_interpreter_without_reprompting(
    client_sessions, fake_server, capsys
):
    session = await connect_session(client_sessions, "operator")
    _fail_logout_for(fake_server, "operator")

    # Only one line is typed, so another prompt would block until the timeout.
    with typed_input("session disconnect"):
        signal = await asyncio.wait_for(
            _connected_interpreter(session, ConnectedSessionCommand).run(), 5
        )

    assert isinstance(signal, ExitClientSessionSignal)
    assert client_sessions.get_all() == []
    _assert_torn_down(session, fake_server, "operator")
    assert _LOGOUT_UNAVAILABLE in capsys.readouterr().out


async def test_exit_command_leaves_the_session_connected(client_sessions, fake_server):
    session = await connect_session(client_sessions, "operator")

    with typed_input("exit"):
        signal = await asyncio.wait_for(
            _connected_interpreter(session, ExitCommand).run(), 5
        )

    assert isinstance(signal, ExitClientSignal)
    assert client_sessions.get_all() == [session]
    _assert_untouched(session, fake_server, "operator")


async def test_client_exit_disconnects_every_session_even_after_a_logout_failure(
    client_sessions, fake_server, alias_file, capsys
):
    # A second session opened before the client exits must be disconnected too.
    other = await connect_session(client_sessions, "other")
    _fail_logout_for(fake_server, "failing")
    client = build_client(username="failing", password="failing-password")

    with typed_input("exit"):
        await asyncio.wait_for(client.run(), 10)

    assert client_sessions.get_all() == []
    _assert_torn_down(other, fake_server, "other")
    assert fake_server.calls("POST", "/logout", user="failing") == 1
    assert all(http.closed for http in fake_server.http_sessions_of("failing"))
    assert _LOGOUT_UNAVAILABLE in capsys.readouterr().out


async def test_teardown_runs_every_step_and_keeps_earlier_failures_as_notes(
    client_sessions,
):
    session = await connect_session(client_sessions, "operator")
    stop_error = RuntimeError("stop failed")
    ws_error = OSError("socket close failed")
    rest_error = RuntimeError("rest failed")
    try:
        # Stub the session's collaborators' public teardown methods: there is no
        # server-side way to make the completion store's stop fail.
        with (
            patch.object(
                session.completion_store, "stop", AsyncMock(side_effect=stop_error)
            ),
            patch.object(
                session.websockets_api, "disconnect", AsyncMock(side_effect=ws_error)
            ),
            patch.object(
                session.rest_api, "disconnect", AsyncMock(side_effect=rest_error)
            ) as rest_cleanup,
        ):
            with pytest.raises(RuntimeError) as raised:
                await session.disconnect()

            # The last failure surfaces; the earlier ones stay visible on it.
            assert raised.value is rest_error
            assert not session.connected
            session.completion_store.stop.assert_awaited_once_with()
            session.websockets_api.disconnect.assert_awaited_once()
            rest_cleanup.assert_awaited_once()
            notes = raised.value.__notes__
            assert len(notes) == 2
            assert str(stop_error) in notes[0]
            assert str(ws_error) in notes[1]
    finally:
        # The stubs above bypassed real teardown; disconnect the real transports so
        # their websocket tasks do not outlive the test on a shared event loop.
        await session.websockets_api.disconnect()
        await session.rest_api.disconnect()


async def test_teardown_finishes_every_step_when_cancelled(client_sessions):
    session = await connect_session(client_sessions, "operator")
    stop_error = RuntimeError("stop failed")
    cancelled = asyncio.CancelledError("cancelled")
    try:
        with (
            patch.object(
                session.completion_store, "stop", AsyncMock(side_effect=stop_error)
            ),
            patch.object(
                session.websockets_api, "disconnect", AsyncMock(side_effect=cancelled)
            ),
            patch.object(session.rest_api, "disconnect", AsyncMock()),
        ):
            with pytest.raises(asyncio.CancelledError) as raised:
                await session.disconnect()

            assert raised.value is cancelled
            assert not session.connected
            session.rest_api.disconnect.assert_awaited_once()
            assert len(raised.value.__notes__) == 1
            assert str(stop_error) in raised.value.__notes__[0]
    finally:
        await session.websockets_api.disconnect()
        await session.rest_api.disconnect()


async def test_failed_completion_refresh_is_reported_without_breaking_the_session(
    client_sessions, fake_server, capsys
):
    session = await connect_session(client_sessions, "operator")
    fake_server.fail("GET", "/assets", 503, "UNAVAILABLE", "Assets unavailable")

    resolved = await session.completion_store.get(Autocomplete.ASSET_ID)

    assert not resolved
    assert session.connected
    assert "Assets unavailable" in capsys.readouterr().out


async def test_completions_without_permission_are_empty_and_say_nothing(
    client_sessions, fake_server, capsys
):
    session = await connect_session(client_sessions, "operator")
    fake_server.fail("GET", "/roles", 403, "FORBIDDEN_ERROR", "No permission")
    capsys.readouterr()

    assert not await session.completion_store.get(Autocomplete.ROLE_ID)
    assert capsys.readouterr().out == ""


def _info_context(session, *flags: str) -> tuple:
    command = ConnectedSessionCommand()
    arguments = ["info", *flags]
    return command, ConnectedContext(
        command="session",
        arguments=arguments,
        raw_input="session " + " ".join(arguments),
        parsed_args=command.parse_arguments(arguments),
        client_session=session,
        repl_state=ReplState(),
    )


@pytest.mark.parametrize("show_password", [False, True])
@pytest.mark.parametrize(
    ("released", "expected"),
    [
        (None, "v0.1.0a1 (Test) (release date unknown)"),
        (
            "2026-11-25T00:00:00+00:00",
            "v0.1.0a1 (Test) released "
            + format_datetime_as_human_readable_str("2026-11-25T00:00:00+00:00"),
        ),
    ],
)
async def test_session_info_shows_the_server_release_and_hides_the_password(
    client_sessions, fake_server, capsys, show_password, released, expected
):
    session = await connect_session(client_sessions, "operator")
    fake_server.respond(
        "GET",
        "/server/release",
        body={"version": "0.1.0a1", "codename": "Test", "datetime_released": released},
    )
    command, context = _info_context(session, *(["-p"] if show_password else []))
    capsys.readouterr()

    assert isinstance(await command.run(context), ContinueSignal)

    output = capsys.readouterr().out
    assert expected in output
    assert ("operator-password" in output) is show_password


@pytest.mark.parametrize(
    ("status", "body", "expected_output"),
    [
        # Operation errors surface the server's message and any detail it sent.
        (
            503,
            {
                "error": {
                    "code": "UNAVAILABLE",
                    "message": "Try later",
                    "detail": {"field": "token"},
                }
            },
            "token",
        ),
        # A transport failure and a malformed body are reported, not raised.
        (
            None,
            aiohttp.ClientConnectionError("connection reset"),
            "RestAPIConnectionError",
        ),
        (200, ValueError("not JSON"), "RestAPIProtocolError"),
    ],
)
async def test_session_info_reports_rest_errors_of_another_session_without_propagating(
    client_sessions, fake_server, capsys, status, body, expected_output
):
    session = await connect_session(client_sessions, "operator")
    current_session = await connect_session(client_sessions, "current")
    fake_server.respond("GET", "/users/me", status or 200, body, user="operator")
    command, context = _info_context(current_session, str(session.client_session_id))
    capsys.readouterr()

    assert isinstance(await command.run(context), ContinueSignal)

    assert expected_output in capsys.readouterr().out
