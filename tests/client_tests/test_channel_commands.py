import asyncio
import contextlib
import sys
import uuid

import pytest
from prompt_toolkit.application.current import get_app_session
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response
from websockets.protocol import State

from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.task_models import TaskModel
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.completions import completions_for
from tests.client_tests.conftest import connect_session, running, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# `channel list`, `channel attach` and `task attach`, typed at the prompt, against the
# in-memory server. Channel output is written to the terminal as is, so it is read from
# what reached the terminal's file rather than from rich's record.

_CTRL_C = "\x03"
_CTRL_D = "\x04"
_CTRL_SQUARE_CLOSE = "\x1d"
# What a session prints once every channel it attached to has closed, or once the user
# left it. Used only to wait for the session to hand the prompt back.
_ALL_CLOSED = "Every channel has closed."
_DETACHED = "Detached."


def _id(label: str) -> str:
    return str(uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_OID, label).bytes, version=4))


def _refused() -> InvalidStatus:
    return InvalidStatus(Response(403, "Forbidden", Headers()))


def _shown(terminal) -> str:
    return terminal.file.getvalue()


async def _wait_until(predicate) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


def _serve_channel(
    fake_server,
    label: str,
    direction: str,
    content_type: str = "TEXT",
    script: tuple[bytes | int, ...] = (),
    inbound_state: str = "OPEN",
) -> str:
    channel_id = _id(label=label)
    fake_server.respond(
        "GET",
        f"/ws/channels/{channel_id}",
        body=wire_payload(
            ChannelModel,
            channel_id=channel_id,
            direction=direction,
            content_type=content_type,
            capacity=1024,
            inbound_state=None if direction == "OUTPUT" else inbound_state,
        ),
    )
    fake_server.channel_scripts[channel_id] = list(script)
    return channel_id


def _serve_task(fake_server, label: str, channels: dict[str, tuple[str, str]]) -> str:
    task_id = _id(label=label)
    for channel_label, direction in channels.values():
        _serve_channel(
            fake_server=fake_server, label=channel_label, direction=direction
        )
    fake_server.respond(
        "GET",
        f"/tasks/{task_id}",
        body=wire_payload(
            TaskModel,
            task_id=task_id,
            agent_id=_id(label="agent"),
            command="shell",
            arguments={},
            status={"state": "RUNNING", "error": None},
            channels={
                name: {
                    "channel_id": _id(label=channel_label),
                    "direction": direction,
                    "content_type": "TEXT",
                }
                for name, (channel_label, direction) in channels.items()
            },
        ),
    )
    return task_id


def _socket_of(fake_server, label: str):
    return next(
        socket
        for socket in fake_server.channel_sockets
        if socket.channel_id == _id(label=label)
    )


@pytest.fixture
async def session(client_sessions):
    return await connect_session(service=client_sessions)


# Runs `interpreter` with `lines` typed, yielding the function that types more. Types
# `exit` once the block ends and waits for the interpreter to finish.
@contextlib.asynccontextmanager
async def _running(interpreter, *lines: str):
    with typed_input(*lines) as type_lines:
        run = asyncio.create_task(interpreter.run())
        try:
            yield type_lines
            type_lines("exit")
            await asyncio.wait_for(run, 10)
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)


def _home(session) -> HomeInterpreter:
    return HomeInterpreter(client_session=session, repl_state=ReplState())


def _agents(session) -> AgentsInterpreter:
    return AgentsInterpreter(client_session=session, repl_state=ReplState())


@pytest.mark.parametrize("full_id", [False, True])
async def test_channel_list_shows_every_open_channel(
    session, fake_server, terminal, full_id
):
    channel_ids = [_id(label="first"), _id(label="second")]
    fake_server.respond(
        "GET",
        "/ws/channels",
        body=[
            wire_payload(ChannelModel, channel_id=channel_id, direction="OUTPUT")
            for channel_id in channel_ids
        ],
    )

    command = "channel list --full-id" if full_id else "channel list"
    async with _running(_home(session=session), command):
        pass

    shown = terminal.export_text()
    for channel_id in channel_ids:
        assert channel_id[:8] in shown
        assert (channel_id in shown) is full_id


async def test_channel_attach_completes_open_channel_ids(session, fake_server):
    channel_id = _id(label="open")
    fake_server.respond(
        "GET",
        "/ws/channels",
        body=[wire_payload(ChannelModel, channel_id=channel_id, direction="OUTPUT")],
    )
    interpreter = _home(session=session)

    async with running(interpreter):
        assert await completions_for(interpreter, "channel attach ") == {channel_id}


@pytest.mark.parametrize(
    ("content_type", "script", "expected"),
    [
        # Text messages concatenate, a code point split across them included.
        (
            "TEXT",
            (b"hel", b"lo \xc3", b"\xa9\n"),
            "hello \u00e9\n",
        ),
        # One JSON value per message, each on one line however it was formatted.
        ("JSON", (b'{\n  "a": 1\n}', b"[2]"), '{"a": 1}\n[2]\n'),
        ("BINARY", (b"\x00\x01AB",), "00 01 41 42"),
        # Only what is meant for the terminal reaches it as is. A line end may be split
        # across messages.
        ("TEXT", (b"\x1b[2Jcleared\r", b"\n"), "\\x1b[2Jcleared\n"),
        ("JSON", (b'"\xc2\x9b2J"',), '"\\x9b2J"\n'),
        # Not valid JSON, or nested too deeply to tell.
        ("JSON", (b"{oops",), "{oops\n"),
        ("JSON", (b"[" * 200_000,), "[" * 200_000 + "\n"),
        (
            "TERMINAL",
            (b"\x1b[1mbold\x1b[0m\r\n",),
            "\x1b[1mbold\x1b[0m\r\n",
        ),
    ],
)
async def test_channel_attach_prints_output_until_the_server_ends_it(
    session, fake_server, terminal, client_sessions, content_type, script, expected
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="out",
        direction="OUTPUT",
        content_type=content_type,
        script=(*script, 1000),
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    assert expected in _shown(terminal=terminal)
    assert client_sessions.get_all() == [session]


# The prompt is drawn over an unfinished line, so text waits for the rest of it.
async def test_channel_attach_shows_a_line_of_text_once_it_is_complete(
    session, fake_server, terminal
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="out",
        direction="OUTPUT",
        script=(b"first\nunfin",),
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: "first\n" in _shown(terminal=terminal))
        assert "unfin" not in _shown(terminal=terminal)
        [socket] = fake_server.channel_sockets
        socket.push(b"ished\nlast")
        await _wait_until(predicate=lambda: "unfinished\n" in _shown(terminal=terminal))
        socket.close_from_server(1000)
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    assert "last\n" in _shown(terminal=terminal)


async def test_channel_attach_save_writes_the_raw_messages_to_the_file(
    session, fake_server, terminal, tmp_path
):
    path = tmp_path / "output.bin"
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="out",
        direction="OUTPUT",
        content_type="BINARY",
        script=(b"\x00\x01", b"AB", 1000),
    )

    async with _running(
        _home(session=session), f"channel attach {channel_id} --save {path}"
    ):
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    assert path.read_bytes() == b"\x00\x01AB"
    assert "00 01" not in _shown(terminal=terminal)


@pytest.mark.parametrize(("key", "ends_input"), [(_CTRL_D, True), (_CTRL_C, False)])
async def test_channel_attach_sends_each_line_and_leaves_on_ctrl_d_or_ctrl_c(
    session, fake_server, terminal, key, ends_input
):
    channel_id = _serve_channel(fake_server=fake_server, label="in", direction="INPUT")

    async with _running(
        _home(session=session), f"channel attach {channel_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        type_lines("one", "two")
        await _wait_until(predicate=lambda: len(socket.received) == 2)
        type_lines(key)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert socket.received == [b"one\n", b"two\n"]
    assert socket.input_ended is ends_input
    assert socket.state is not State.OPEN


# A half that is left alone, as after deleting the other, cannot be sent.
@pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows hands over an emoji as two halves"
)
@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        ("\ud83d\ude00", "\U0001f600\n".encode()),
        ("a\ud83d", "a\ufffd\n".encode()),
    ],
)
async def test_a_line_with_an_emoji_in_halves_is_sent(
    session, fake_server, terminal, typed, sent
):
    channel_id = _serve_channel(fake_server=fake_server, label="in", direction="INPUT")

    async with _running(
        _home(session=session), f"channel attach {channel_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        type_lines(typed)
        await _wait_until(predicate=lambda: socket.received)
        type_lines(_CTRL_C)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert socket.received == [sent]


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows hands over characters, not bytes"
)
async def test_a_line_that_is_not_utf_8_is_sent_as_it_is(
    session, fake_server, terminal
):
    channel_id = _serve_channel(fake_server=fake_server, label="in", direction="INPUT")

    async with _running(
        _home(session=session), f"channel attach {channel_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        get_app_session().input.send_bytes(b"caf\xe9\r")
        await _wait_until(predicate=lambda: socket.received)
        type_lines(_CTRL_C)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert socket.received == [b"caf\xe9\n"]


async def test_a_terminal_that_goes_away_detaches(session, fake_server, terminal):
    channel_id = _serve_channel(fake_server=fake_server, label="in", direction="INPUT")

    with typed_input(f"channel attach {channel_id}"):
        run = asyncio.create_task(_home(session=session).run())
        try:
            await _wait_until(predicate=lambda: fake_server.channel_sockets)
            get_app_session().input.close()
            await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)

    [socket] = fake_server.channel_sockets
    assert socket.close_code == 1001


async def test_the_terminal_is_restored_after_a_program_that_did_not(
    session, fake_server, terminal
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="out",
        direction="OUTPUT",
        content_type="TERMINAL",
        # The switch to the alternate screen is split across messages.
        script=(b"\x1b[?10", b"49h\x1b[?1003h\x1b[?25l\x1b[31mprogram", 1000),
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    after = _shown(terminal=terminal).split("program", 1)[1]
    for sequence in ("\x1b[?1049l", "\x1b[?1003l", "\x1b[?25h", "\x1b[0m"):
        assert sequence in after


# Someone else ended the input before. The output goes on.
@pytest.mark.parametrize("typed", ["too late", _CTRL_D], ids=["line", "end"])
async def test_a_channel_whose_input_was_ended_says_so(
    session, fake_server, terminal, typed
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="both",
        direction="BIDIRECTIONAL",
        inbound_state="CLOSED",
    )

    async with _running(
        _home(session=session), f"channel attach {channel_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        type_lines(typed)
        await _wait_until(
            predicate=lambda: "does not take input" in _shown(terminal=terminal)
        )
        socket.push(b"still running\n")
        await _wait_until(
            predicate=lambda: "still running" in _shown(terminal=terminal)
        )
        type_lines(_CTRL_C)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert socket.received == []


async def test_a_terminal_channel_gets_every_key_as_it_is_pressed(
    session, fake_server, terminal
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="screen",
        direction="BIDIRECTIONAL",
        content_type="TERMINAL",
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        keyboard = get_app_session().input
        sent = b""
        # None is followed by Enter: a letter, up, Ctrl-C, Ctrl-D, Escape alone, a paste.
        for keys in (
            "w",
            "\u00e9",
            "\x1b[A",
            _CTRL_C,
            _CTRL_D,
            "\x1b",
            "\x1b[200~a\rb\x1b[201~",
        ):
            keyboard.send_text(keys)
            sent += keys.encode()
            await _wait_until(
                predicate=lambda expected=sent: b"".join(socket.received) == expected
            )
        # Ctrl-] in a paste is text.
        paste = f"\x1b[200~{_CTRL_SQUARE_CLOSE}\x1b[201~"
        keyboard.send_text(paste)
        sent += paste.encode()
        await _wait_until(predicate=lambda: b"".join(socket.received) == sent)
        assert socket.close_code is None
        keyboard.send_text(f"q{_CTRL_SQUARE_CLOSE}")
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert socket.received[-1] == b"q"
    assert socket.close_code == 1001


@pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows hands over an emoji as two halves"
)
async def test_a_terminal_channel_gets_an_emoji_typed_in_halves(
    session, fake_server, terminal
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="screen",
        direction="BIDIRECTIONAL",
        content_type="TERMINAL",
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        keyboard = get_app_session().input
        for half in "\ud83d\ude00":
            keyboard.send_text(half)
            await asyncio.sleep(0.02)
        await _wait_until(predicate=lambda: socket.received)
        keyboard.send_text(_CTRL_SQUARE_CLOSE)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert b"".join(socket.received) == "\U0001f600".encode()


# How terminals spell out Ctrl-] once a program asked for it, the second with Num Lock on
# and the last on Windows.
@pytest.mark.parametrize(
    "keys",
    ["\x1b[93;5u", "\x1b[93;133u", "\x1b[27;5;93~", "\x1b[221;27;29;1;8;1_"],
)
async def test_ctrl_square_bracket_detaches_with_extended_key_reporting(
    session, fake_server, terminal, keys
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="in",
        direction="INPUT",
        content_type="TERMINAL",
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        get_app_session().input.send_text(keys)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert fake_server.channel_sockets[0].received == []


@pytest.mark.parametrize("key", [_CTRL_C, _CTRL_D])
async def test_an_output_is_shown_without_a_prompt_until_ctrl_c_or_ctrl_d(
    session, fake_server, terminal, key
):
    channel_id = _serve_channel(
        fake_server=fake_server,
        label="out",
        direction="OUTPUT",
        content_type="TERMINAL",
        script=(b"box\x1b[2;3H*",),
    )

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        await _wait_until(predicate=lambda: "*" in _shown(terminal=terminal))
        assert get_app_session().app is None
        get_app_session().input.send_text(f"ignored\r{key}")
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert fake_server.channel_sockets[0].close_code == 1001


async def test_ctrl_c_detaches_while_a_line_waits_for_the_server_to_take_it(
    session, fake_server, terminal, client_sessions
):
    channel_id = _serve_channel(fake_server=fake_server, label="in", direction="INPUT")
    fake_server.grants_channel_credit = False

    async with _running(
        _home(session=session), f"channel attach {channel_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        type_lines("stuck", _CTRL_C)
        await _wait_until(predicate=lambda: _DETACHED in _shown(terminal=terminal))

    assert socket.received == []
    assert socket.close_code == 1001
    assert client_sessions.get_all() == [session]


@pytest.mark.parametrize("failure", ["refused", "closed"])
async def test_a_channel_that_cannot_be_attached_to_is_reported_and_keeps_the_session(
    session, fake_server, terminal, client_sessions, failure
):
    channel_id = _serve_channel(
        fake_server=fake_server, label="busy", direction="OUTPUT", script=(4409,)
    )
    if failure == "refused":
        fake_server.channel_open_errors[channel_id] = _refused()

    async with _running(_home(session=session), f"channel attach {channel_id}"):
        if failure == "closed":
            await _wait_until(
                predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal)
            )

    assert ("4409" if failure == "closed" else "rejected") in _shown(terminal=terminal)
    assert client_sessions.get_all() == [session]


# Without either websocket permission the ticket is refused, and with only the one for
# events the channel is.
@pytest.mark.parametrize("refused", ["ticket", "channel"])
async def test_attaching_without_permission_names_the_permission(
    session, fake_server, terminal, client_sessions, refused
):
    task_id = _serve_task(
        fake_server=fake_server, label="task", channels={"out": ("out", "OUTPUT")}
    )
    method, path = {
        "ticket": ("POST", "/ws/tickets"),
        "channel": ("GET", f"/ws/channels/{_id(label='out')}"),
    }[refused]
    fake_server.fail(method, path, 403, "FORBIDDEN_ERROR", "Forbidden")

    async with _running(_agents(session=session), f"task attach {task_id}"):
        pass

    shown = " ".join(_shown(terminal=terminal).split())
    assert "Your role lacks the USE_CHANNELS_WEBSOCKET permission." in shown
    assert client_sessions.get_all() == [session]


async def test_task_attach_prefixes_each_channel_and_sends_input_to_the_input_channel(
    session, fake_server, terminal
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={
            "stdout": ("stdout", "OUTPUT"),
            "stderr": ("stderr", "OUTPUT"),
            "stdin": ("stdin", "INPUT"),
        },
    )
    fake_server.channel_scripts[_id(label="stdout")] = [b"out\npart", 1000]
    fake_server.channel_scripts[_id(label="stderr")] = [b"err\n", 1000]

    async with _running(
        _agents(session=session), f"task attach {task_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: len(fake_server.channel_sockets) == 3)
        stdin = _socket_of(fake_server=fake_server, label="stdin")
        await _wait_until(predicate=lambda: "[stderr] err" in _shown(terminal=terminal))
        type_lines("hello", _CTRL_D)
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    shown = _shown(terminal=terminal)
    assert "[stdout] out\n" in shown
    # A last line without a newline is still written once its channel ends.
    assert "[stdout] part\n" in shown
    assert stdin.received == [b"hello\n"]
    assert stdin.input_ended


async def test_ending_the_input_of_one_channel_goes_on_showing_its_output(
    session, fake_server, terminal
):
    channel_id = _serve_channel(
        fake_server=fake_server, label="both", direction="BIDIRECTIONAL"
    )

    async with _running(
        _home(session=session), f"channel attach {channel_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: fake_server.channel_sockets)
        [socket] = fake_server.channel_sockets
        type_lines("hello", _CTRL_D)
        await _wait_until(predicate=lambda: socket.input_ended)
        socket.push(b"the answer\n")
        await _wait_until(predicate=lambda: "the answer" in _shown(terminal=terminal))
        assert socket.close_code is None
        socket.close_from_server(1000)
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    assert socket.received == [b"hello\n"]
    assert "attach again" not in _shown(terminal=terminal)


async def test_ending_the_input_goes_on_showing_the_output(
    session, fake_server, terminal
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={"stdin": ("stdin", "INPUT"), "stdout": ("stdout", "OUTPUT")},
    )

    async with _running(
        _agents(session=session), f"task attach {task_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: len(fake_server.channel_sockets) == 2)
        stdin = _socket_of(fake_server=fake_server, label="stdin")
        stdout = _socket_of(fake_server=fake_server, label="stdout")
        type_lines("hello", _CTRL_D)
        await _wait_until(predicate=lambda: stdin.input_ended)
        stdout.push(b"after the input\n")
        await _wait_until(
            predicate=lambda: "after the input\n" in _shown(terminal=terminal)
        )
        assert stdout.close_code is None
        stdout.close_from_server(1000)
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    assert stdin.received == [b"hello\n"]


async def test_ending_an_input_the_server_closed_goes_on_showing_the_output(
    session, fake_server, terminal
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={"stdin": ("stdin", "INPUT"), "stdout": ("stdout", "OUTPUT")},
    )

    async with _running(
        _agents(session=session), f"task attach {task_id}"
    ) as type_lines:
        await _wait_until(predicate=lambda: len(fake_server.channel_sockets) == 2)
        _socket_of(fake_server=fake_server, label="stdin").close_from_server(4410)
        await _wait_until(predicate=lambda: "4410" in _shown(terminal=terminal))
        type_lines(_CTRL_D)
        stdout = _socket_of(fake_server=fake_server, label="stdout")
        stdout.push(b"still running\n")
        await _wait_until(
            predicate=lambda: "still running\n" in _shown(terminal=terminal)
        )
        stdout.close_from_server(1000)
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))


async def test_task_attach_leaves_the_only_output_as_it_is(
    session, fake_server, terminal
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={"stdin": ("stdin", "INPUT"), "screen": ("screen", "OUTPUT")},
    )
    fake_server.channel_scripts[_id(label="stdin")] = [1000]
    fake_server.channel_scripts[_id(label="screen")] = [b"one\n", b"two\n", 1000]

    async with _running(_agents(session=session), f"task attach {task_id}"):
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    shown = _shown(terminal=terminal)
    assert "one\ntwo\n" in shown
    assert "[screen]" not in shown


async def test_task_attach_shows_what_was_sent_before_a_later_channel_failed(
    session, fake_server, terminal, client_sessions
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={"stdout": ("stdout", "OUTPUT"), "stderr": ("stderr", "OUTPUT")},
    )
    # Sent as soon as the first channel is attached to, before the second is refused.
    fake_server.channel_scripts[_id(label="stdout")] = [b"early\n"]
    fake_server.channel_open_errors[_id(label="stderr")] = _refused()

    async with _running(_agents(session=session), f"task attach {task_id}"):
        await _wait_until(predicate=lambda: "rejected" in _shown(terminal=terminal))

    assert "[stdout] early\n" in _shown(terminal=terminal)
    assert _socket_of(fake_server=fake_server, label="stdout").close_code == 1001
    assert client_sessions.get_all() == [session]


async def test_task_attach_goes_on_with_the_channels_that_are_still_open(
    session, fake_server, terminal
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={"stdout": ("stdout", "OUTPUT"), "stderr": ("stderr", "OUTPUT")},
    )
    fake_server.channel_scripts[_id(label="stdout")] = [4404]
    fake_server.channel_scripts[_id(label="stderr")] = [b"err\n", 1000]

    async with _running(_agents(session=session), f"task attach {task_id}"):
        await _wait_until(predicate=lambda: _ALL_CLOSED in _shown(terminal=terminal))

    shown = _shown(terminal=terminal)
    assert "is no longer open" in shown
    assert "[stderr] err\n" in shown


@pytest.mark.parametrize("arguments", ["", "--input stdout", "--input missing"])
async def test_task_attach_without_one_input_channel_to_send_to_attaches_nothing(
    session, fake_server, terminal, arguments
):
    task_id = _serve_task(
        fake_server=fake_server,
        label="task",
        channels={
            "stdout": ("stdout", "OUTPUT"),
            "first": ("first", "INPUT"),
            "second": ("second", "INPUT"),
        },
    )

    async with _running(_agents(session=session), f"task attach {task_id} {arguments}"):
        pass

    assert fake_server.channel_sockets == []
    shown = terminal.export_text()
    assert "first" in shown
    assert "second" in shown
