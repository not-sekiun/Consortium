import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import consortium.client.commands.core_commands.alias as alias_module
import consortium.client.utils.ui_utils as ui_utils
from consortium.client.client_session import ClientSession
from consortium.client.commands.agents_interpreter_commands.agent_task import (
    TaskCommand,
)
from consortium.client.commands.core_commands.alias import AliasCommand
from consortium.client.models.alias_models import Alias
from consortium.client.models.context_models import (
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from consortium.client.utils.ui_utils import confirm_yes_no

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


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

    monkeypatch.setattr(ui_utils, "PromptSession", lambda: InterruptSession())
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
def alias_file(tmp_path, monkeypatch):
    path = tmp_path / "aliases.json"
    path.write_text(
        json.dumps({"local_aliases": {"my_alias": "help"}, "global_aliases": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(alias_module.client_config, "ALIASES_JSON_FILE", path)
    return path


async def test_alias_set_declined_keeps_original_alias_and_file(alias_file):
    original_bytes = alias_file.read_bytes()
    command = AliasCommand()
    aliases = {"my_alias": Alias(command="help", is_global=False)}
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
    assert aliases == {"my_alias": Alias(command="help", is_global=False)}
    assert alias_file.read_bytes() == original_bytes


async def test_alias_set_confirmed_overwrites_existing_alias(alias_file):
    command = AliasCommand()
    aliases = {"my_alias": Alias(command="help", is_global=False)}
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
        pipe.send_text("y\n")
        signal = await command.run(context)

    assert isinstance(signal, ContinueSignal)
    assert aliases == {"my_alias": Alias(command="home", is_global=False)}
    assert json.loads(alias_file.read_text(encoding="utf-8")) == {
        "local_aliases": {"my_alias": "home"},
        "global_aliases": {},
    }


def _make_task_context(command: TaskCommand, args: list[str], rest_api):
    client_session = object.__new__(ClientSession)
    client_session.rest_api = rest_api
    return ConnectedContext(
        command="task",
        arguments=args,
        parsed_args=command.parse_arguments(args),
        raw_input="task " + " ".join(args),
        repl_state=ReplState(aliases={}),
        client_session=client_session,
    )


async def test_task_watch_high_limit_declined_cancels_without_rest_call():
    command = TaskCommand()
    rest_api = SimpleNamespace(get_agent_task_by_task_id=AsyncMock())
    context = _make_task_context(
        command, ["watch", "task-123", "--limit", "150"], rest_api
    )

    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("n\n")
        signal = await command.run(context)

    assert isinstance(signal, ContinueSignal)
    rest_api.get_agent_task_by_task_id.assert_not_awaited()


async def test_task_watch_high_limit_confirmed_fetches_task():
    command = TaskCommand()
    rest_api = SimpleNamespace(
        get_agent_task_by_task_id=AsyncMock(
            return_value={
                "task_id": "task-123",
                "command": "pwd",
                "arguments": {},
                "status": {"state": "SUCCEEDED", "error": None},
                "datetime_created": "2026-01-01T00:00:00+00:00",
                "datetime_started": "2026-01-01T00:00:00+00:00",
                "datetime_completed": "2026-01-01T00:00:01+00:00",
                "event_log": {
                    "current_progress": None,
                    "total_count": 0,
                    "entries": [],
                },
            }
        )
    )
    context = _make_task_context(
        command, ["watch", "task-123", "--limit", "150"], rest_api
    )

    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("y\n")
        signal = await command.run(context)

    assert isinstance(signal, ContinueSignal)
    rest_api.get_agent_task_by_task_id.assert_awaited_once_with(
        task_id="task-123",
        limit=150,
        offset=None,
    )
