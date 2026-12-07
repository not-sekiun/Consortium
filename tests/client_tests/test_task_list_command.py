from __future__ import annotations

from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
from pydantic import SecretStr

from consortium.client.client_rest_api import RestAPI
from consortium.client.commands.agents_interpreter_commands.agent_task import (
    TaskCommand as AgentsTaskCommand,
)
from consortium.client.commands.interact_agent_interpreter_commands.agent_task import (
    TaskCommand as InteractTaskCommand,
)
from consortium.client.models.interpreter_signal_models import ContinueSignal

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _agent(agent_id: str, name: str):
    return {
        "agent_id": agent_id,
        "name": name,
        "agent_type": {
            "agent_capabilities": {
                "shell": {
                    "name": "shell",
                    "options": {
                        "command": {"required": True},
                        "timeout": {"required": False},
                    },
                }
            }
        },
    }


def _task(task_id: str, agent_id: str, state: str, command: str = "shell"):
    return {
        "task_id": task_id,
        "agent_id": agent_id,
        "command": command,
        "arguments": {"command": "whoami", "timeout": 10},
        "status": {"state": state, "error": None},
        "datetime_started": "2026-01-01T00:00:00+00:00",
    }


def _context(rest_api, parsed_args: Namespace, **extra):
    return SimpleNamespace(
        client_session=SimpleNamespace(rest_api=rest_api),
        parsed_args=parsed_args,
        **extra,
    )


async def test_task_list_all_agents_fetches_tasks_once_and_groups_by_agent(capsys):
    agents = [_agent("a-1", "Alpha"), _agent("a-2", "Beta"), _agent("a-3", "Gamma")]
    tasks = [
        _task("t-1", "a-1", "QUEUED"),
        _task("t-2", "a-1", "RUNNING"),
        _task("t-3", "a-3", "SUCCEEDED"),
    ]
    rest_api = SimpleNamespace(
        get_all_agents=AsyncMock(return_value=agents),
        get_all_agent_tasks=AsyncMock(return_value=tasks),
    )

    cmd = AgentsTaskCommand()
    signal = await cmd.run(_context(rest_api, cmd.parse_arguments(["list"])))

    assert isinstance(signal, ContinueSignal)
    rest_api.get_all_agents.assert_awaited_once_with()
    rest_api.get_all_agent_tasks.assert_awaited_once_with(agent_id=None)

    out = capsys.readouterr().out
    assert "Tasks For 'Alpha' (a-1)" in out
    assert "Tasks For 'Gamma' (a-3)" in out
    assert "t-1" in out
    assert "t-2" in out
    assert "t-3" in out
    assert "'Beta' (a-2)" in out
    assert "No tasks found for the following agents" in out


async def test_task_list_with_no_agents_skips_task_fetch(capsys):
    rest_api = SimpleNamespace(
        get_all_agents=AsyncMock(return_value=[]),
        get_all_agent_tasks=AsyncMock(return_value=[]),
    )

    cmd = AgentsTaskCommand()
    signal = await cmd.run(_context(rest_api, cmd.parse_arguments(["list"])))

    assert isinstance(signal, ContinueSignal)
    rest_api.get_all_agent_tasks.assert_not_awaited()
    assert "No tasks to list. No agents found." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("flags", "expected_status"),
    [
        (["--queued"], "QUEUED"),
        (["--running"], "RUNNING"),
    ],
)
async def test_task_list_single_status_passes_status_query_param(
    flags, expected_status
):
    agents = [_agent("a-1", "Alpha")]
    rest_api = SimpleNamespace(
        get_all_agents=AsyncMock(return_value=agents),
        get_all_agent_tasks=AsyncMock(return_value=[]),
    )

    cmd = AgentsTaskCommand()
    await cmd.run(_context(rest_api, cmd.parse_arguments(["list", *flags])))

    rest_api.get_all_agent_tasks.assert_awaited_once_with(
        agent_id=None,
        status=expected_status,
    )


@pytest.mark.parametrize(
    ("flags", "expected_task_ids", "excluded_task_ids"),
    [
        (["--completed"], {"t-ok", "t-fail", "t-err"}, {"t-q", "t-r"}),
        (
            ["--queued", "--completed"],
            {"t-q", "t-ok", "t-fail", "t-err"},
            {"t-r"},
        ),
    ],
)
async def test_task_list_completed_filters_in_single_fetch(
    flags, expected_task_ids, excluded_task_ids, capsys
):
    agents = [_agent("a-1", "Alpha")]
    tasks = [
        _task("t-q", "a-1", "QUEUED"),
        _task("t-r", "a-1", "RUNNING"),
        _task("t-ok", "a-1", "SUCCEEDED"),
        _task("t-fail", "a-1", "FAILED"),
        _task("t-err", "a-1", "ERRORED"),
    ]
    rest_api = SimpleNamespace(
        get_all_agents=AsyncMock(return_value=agents),
        get_all_agent_tasks=AsyncMock(return_value=tasks),
    )

    cmd = AgentsTaskCommand()
    await cmd.run(_context(rest_api, cmd.parse_arguments(["list", *flags])))

    rest_api.get_all_agent_tasks.assert_awaited_once_with(agent_id=None)
    out = capsys.readouterr().out
    for tid in expected_task_ids:
        assert tid in out
    for tid in excluded_task_ids:
        assert tid not in out


async def test_task_list_queued_and_running_filters_server_side_and_deduplicates(
    capsys,
):
    agents = [_agent("a-1", "Alpha"), _agent("a-2", "Beta")]

    async def fake_get_tasks(*, agent_id=None, status=None):
        assert agent_id is None
        if status == "QUEUED":
            return [
                _task("t-q", "a-1", "QUEUED"),
                _task("t-moved", "a-1", "QUEUED"),
            ]
        if status == "RUNNING":
            return [
                _task("t-moved", "a-1", "RUNNING"),
                _task("t-r", "a-2", "RUNNING"),
            ]
        raise AssertionError(f"Unexpected unfiltered status={status!r}")

    rest_api = SimpleNamespace(
        get_all_agents=AsyncMock(return_value=agents),
        get_all_agent_tasks=AsyncMock(side_effect=fake_get_tasks),
    )

    cmd = AgentsTaskCommand()
    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["list", "--queued", "--running"]))
    )

    assert rest_api.get_all_agent_tasks.await_count == 2
    assert rest_api.get_all_agent_tasks.await_args_list[0].kwargs == {
        "agent_id": None,
        "status": "QUEUED",
    }
    assert rest_api.get_all_agent_tasks.await_args_list[1].kwargs == {
        "agent_id": None,
        "status": "RUNNING",
    }
    out = capsys.readouterr().out
    assert "t-q" in out
    assert "t-r" in out
    assert out.count("t-moved") == 1


async def test_task_list_for_specific_agent_and_interact_agent_uses_single_fetch(
    capsys,
):
    agent = _agent("a-1", "Alpha")
    tasks = [_task("t-q", "a-1", "QUEUED"), _task("t-ok", "a-1", "SUCCEEDED")]
    rest_api = SimpleNamespace(
        get_agent_by_agent_id=AsyncMock(return_value=agent),
        get_all_agent_tasks=AsyncMock(return_value=tasks),
    )

    agents_cmd = AgentsTaskCommand()
    await agents_cmd.run(
        _context(
            rest_api,
            agents_cmd.parse_arguments(["list", "a-1", "--queued", "--completed"]),
        )
    )
    rest_api.get_all_agent_tasks.assert_awaited_once_with(agent_id="a-1")
    out = capsys.readouterr().out
    assert "t-q" in out
    assert "t-ok" in out

    rest_api.get_all_agent_tasks.reset_mock()
    interact_cmd = InteractTaskCommand()
    await interact_cmd.run(
        _context(
            rest_api,
            interact_cmd.parse_arguments(["list", "--running"]),
            agent=agent,
        )
    )
    rest_api.get_all_agent_tasks.assert_awaited_once_with(
        agent_id="a-1",
        status="RUNNING",
    )


@pytest.mark.parametrize(
    ("kwargs", "expected_params"),
    [
        ({}, None),
        ({"agent_id": "a-1"}, {"agent_id": "a-1"}),
        ({"status": "QUEUED"}, {"status": "QUEUED"}),
        (
            {"agent_id": "a-1", "status": "RUNNING"},
            {"agent_id": "a-1", "status": "RUNNING"},
        ),
    ],
)
async def test_rest_api_get_all_agent_tasks_query_params(
    monkeypatch, kwargs, expected_params
):
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = None
    response.json = AsyncMock(return_value=[])
    response.__aenter__.return_value = response

    session = Mock(closed=False)
    session.headers = {}
    session.request.return_value = response

    api = RestAPI(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    api.logged_in = True
    api._session = session

    result = await api.get_all_agent_tasks(**kwargs)

    assert result == []
    call_args, call_kwargs = session.request.call_args
    assert call_args == ("GET", "http://localhost:9999/api/tasks/all")
    if expected_params is None:
        assert "params" not in call_kwargs
    else:
        assert call_kwargs["params"] == expected_params
