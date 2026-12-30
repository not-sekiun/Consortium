import asyncio
import contextlib
import json

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import consortium.client.ui.prompts as prompts
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.task_models import TaskModel
from consortium.client.commands.core_commands.alias import AliasCommand
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.models.alias_models import Alias
from consortium.client.models.context_models import (
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.ui.prompts import confirm_yes_no
from tests.client_tests.conftest import connect_session, eventually, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("raw_input", "expected"),
    [
        ("y\n", True),
        ("YES\n", True),
        ("n\n", False),
        ("\n", False),
    ],
)
async def test_confirm_yes_no_parses_pipe_responses(raw_input, expected):
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text(raw_input)
        assert await confirm_yes_no("Continue? [y/N]: ") is expected


async def test_confirm_yes_no_returns_false_on_eof():
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.close()
        assert await confirm_yes_no("Continue? [y/N]: ") is False


async def test_confirm_yes_no_returns_false_on_keyboard_interrupt(monkeypatch):
    class InterruptSession:
        async def prompt_async(self, *, message):
            raise KeyboardInterrupt

    monkeypatch.setattr(prompts, "PromptSession", lambda: InterruptSession())
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        assert await confirm_yes_no("Continue? [y/N]: ") is False


async def test_confirm_yes_no_propagates_cancelled_error():
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        prompt_task = asyncio.create_task(confirm_yes_no("Continue? [y/N]: "))
        await asyncio.sleep(0.01)
        prompt_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await prompt_task


async def test_confirm_yes_no_yields_to_concurrent_asyncio_tasks():
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        ticks = 0
        ticked = asyncio.Event()

        async def background_ticker():
            nonlocal ticks
            while True:
                ticks += 1
                if ticks >= 3:
                    ticked.set()
                await asyncio.sleep(0.01)

        ticker_task = asyncio.create_task(background_ticker())
        prompt_task = asyncio.create_task(confirm_yes_no("Continue? [y/N]: "))
        try:
            await asyncio.wait_for(ticked.wait(), timeout=2.0)
            assert ticks >= 3
            assert not prompt_task.done()
            pipe.send_text("y\n")
            assert await asyncio.wait_for(prompt_task, timeout=2.0) is True
        finally:
            ticker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ticker_task


@pytest.fixture
def alias_file(alias_file):
    alias_file.write_text(
        json.dumps({"local_aliases": {"my_alias": "help"}, "global_aliases": {}}),
        encoding="utf-8",
    )
    return alias_file


async def test_alias_set_declined_keeps_original_alias_and_file(alias_file):
    original_bytes = alias_file.read_bytes()
    command = AliasCommand()
    aliases = {"my_alias": Alias(command="help", is_global=False, source=alias_file)}
    context = DisconnectedContext(
        command="alias",
        arguments=["set", "my_alias", "home"],
        parsed_args=command.parse_arguments(["set", "my_alias", "home"]),
        raw_input="alias set my_alias home",
        repl_state=ReplState(aliases=aliases),
    )

    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("n\n")
        signal = await command.run(context)

    assert isinstance(signal, ContinueSignal)
    assert aliases == {
        "my_alias": Alias(command="help", is_global=False, source=alias_file)
    }
    assert alias_file.read_bytes() == original_bytes


# With --yes nothing is typed, so asking would wait until the timeout.
@pytest.mark.parametrize(("flags", "answer"), [([], "y\n"), (["--yes"], "")])
async def test_alias_set_confirmed_overwrites_existing_alias(alias_file, flags, answer):
    command = AliasCommand()
    aliases = {"my_alias": Alias(command="help", is_global=False, source=alias_file)}
    context = DisconnectedContext(
        command="alias",
        arguments=["set", *flags, "my_alias", "home"],
        parsed_args=command.parse_arguments(["set", *flags, "my_alias", "home"]),
        raw_input="alias set my_alias home",
        repl_state=ReplState(aliases=aliases),
    )

    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text(answer)
        signal = await asyncio.wait_for(command.run(context), 5)

    assert isinstance(signal, ContinueSignal)
    assert aliases == {
        "my_alias": Alias(command="home", is_global=False, source=alias_file)
    }
    assert json.loads(alias_file.read_text(encoding="utf-8")) == {
        "local_aliases": {"my_alias": "home"},
        "global_aliases": {},
    }


# A watch past the limit asks first. It runs at the agents prompt on a session against
# the in-memory server, the answer typed as the next line.
_TASK_ID = "5b6c7d8e-9f0a-4b1c-8d2e-3f4a5b6c7d8e"


def _task(state: str) -> dict:
    return wire_payload(
        TaskModel,
        task_id=_TASK_ID,
        command="pwd",
        arguments={},
        status={"state": state, "error": None},
        datetime_created="2026-01-01T00:00:00+00:00",
        datetime_started="2026-01-01T00:00:00+00:00",
        datetime_completed="2026-01-01T00:00:01+00:00",
        event_log={"current_progress": None, "total_count": 0, "entries": []},
    )


async def _watch_task(client_sessions, answer: str) -> None:
    session = await connect_session(client_sessions)
    interpreter = AgentsInterpreter(client_session=session, repl_state=ReplState())
    with typed_input(f"task watch {_TASK_ID} --limit 150", answer, "exit"):
        await asyncio.wait_for(interpreter.run(), 5)


async def test_task_watch_high_limit_declined_cancels_without_rest_call(
    client_sessions, fake_server
):
    await _watch_task(client_sessions, "n")

    assert fake_server.calls("GET", f"/tasks/{_TASK_ID}") == 0


async def test_task_watch_high_limit_confirmed_fetches_task(
    client_sessions, fake_server
):
    fake_server.respond("GET", f"/tasks/{_TASK_ID}", body=_task("SUCCEEDED"))

    await _watch_task(client_sessions, "y")

    assert fake_server.calls("GET", f"/tasks/{_TASK_ID}") == 1
    assert fake_server.bodies("GET", f"/tasks/{_TASK_ID}")[0]["params"] == {
        "limit": 150
    }


async def test_a_watch_ends_when_the_connection_is_lost(client_sessions, fake_server):
    fake_server.respond("GET", f"/tasks/{_TASK_ID}", body=_task("RUNNING"))
    session = await connect_session(client_sessions)
    interpreter = AgentsInterpreter(client_session=session, repl_state=ReplState())

    # Nothing is typed after it: a new prompt would block until the timeout.
    with typed_input(f"task watch {_TASK_ID}"):
        run = asyncio.create_task(interpreter.run())

        async def watching() -> bool:
            return fake_server.calls("GET", f"/tasks/{_TASK_ID}") > 0

        await eventually(watching)
        fake_server.sockets_of("operator")[0].drop()
        signal = await asyncio.wait_for(run, 5)

    assert isinstance(signal, ExitClientSessionSignal)
    assert client_sessions.get_all() == []


@pytest.mark.parametrize(("answer", "deletions"), [("yes", 1), ("n", 0), ("\x04", 0)])
async def test_deleting_an_active_agent_asks_first(
    client_sessions, fake_server, answer, deletions
):
    path = f"/agents/{_TASK_ID}"
    fake_server.respond(
        "GET", path, body=wire_payload(AgentModel, agent_id=_TASK_ID, status="ACTIVE")
    )
    fake_server.respond("DELETE", path, 204)
    session = await connect_session(client_sessions)
    interpreter = AgentsInterpreter(client_session=session, repl_state=ReplState())
    with typed_input(f"delete {_TASK_ID}", answer, "exit"):
        await asyncio.wait_for(interpreter.run(), 5)

    assert fake_server.calls("DELETE", path) == deletions


async def test_deleting_a_listener_with_agents_asks_first(client_sessions, fake_server):
    path = f"/listeners/{_TASK_ID}"
    fake_server.respond(
        "GET",
        path,
        body=wire_payload(
            ListenerModel,
            listener_id=_TASK_ID,
            status={"state": "STOPPED"},
            connected_agents=[{"agent_id": _TASK_ID}],
        ),
    )
    fake_server.respond("DELETE", path, 204)
    session = await connect_session(client_sessions)
    interpreter = ListenersInterpreter(client_session=session, repl_state=ReplState())
    with typed_input(f"delete {_TASK_ID}", "n", "exit"):
        await asyncio.wait_for(interpreter.run(), 5)

    assert fake_server.calls("DELETE", path) == 0


# From a resource file, whose next line would otherwise not be read until someone answers.
@pytest.mark.parametrize(
    ("interpreter_class", "path", "body"),
    [
        (
            AgentsInterpreter,
            f"/agents/{_TASK_ID}",
            wire_payload(AgentModel, agent_id=_TASK_ID, status="ACTIVE"),
        ),
        (
            ListenersInterpreter,
            f"/listeners/{_TASK_ID}",
            wire_payload(
                ListenerModel,
                listener_id=_TASK_ID,
                status={"state": "STOPPED"},
                connected_agents=[{"agent_id": _TASK_ID}],
            ),
        ),
    ],
)
async def test_delete_with_yes_does_not_ask(
    client_sessions, fake_server, interpreter_class, path, body
):
    fake_server.respond("GET", path, body=body)
    fake_server.respond("DELETE", path, 204)
    session = await connect_session(client_sessions)
    repl_state = ReplState()
    repl_state.resource_commands.extend([f"delete --yes {_TASK_ID}", "exit"])
    interpreter = interpreter_class(client_session=session, repl_state=repl_state)
    with typed_input():
        await asyncio.wait_for(interpreter.run(), 5)

    assert fake_server.calls("DELETE", path) == 1
