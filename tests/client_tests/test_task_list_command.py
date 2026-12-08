import asyncio

import pytest

from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input

pytestmark = pytest.mark.anyio

# `task list`, typed at the agents prompt and at one agent's prompt, against an
# in-memory server whose task route filters by the agent_id and status it is sent.
# Checks are on which tasks the user is shown and how many listings were fetched.

_DATETIME = "2026-01-01T00:00:00+00:00"


def _agent(agent_id: str, name: str) -> dict:
    return {
        "agent_id": agent_id,
        "name": name,
        "agent_type": {"name": "TestAgent", "agent_capabilities": {}},
        "endpoint": "10.0.0.1",
        "datetime_last_checked_in": _DATETIME,
        "status": "ONLINE",
    }


def _task(task_id: str, agent_id: str, state: str) -> dict:
    return {
        "task_id": task_id,
        "agent_id": agent_id,
        "command": "shell",
        "arguments": {"command": "whoami", "timeout": 10},
        "status": {"state": state, "error": None},
        "datetime_started": _DATETIME,
    }


def _serve(fake_server, agents: list[dict], tasks: list[dict]) -> None:
    async def task_listing():
        params = fake_server.bodies("GET", "/tasks/all")[-1].get("params") or {}
        return [
            task
            for task in tasks
            if params.get("agent_id", task["agent_id"]) == task["agent_id"]
            and params.get("status", task["status"]["state"]) == task["status"]["state"]
        ]

    fake_server.respond("GET", "/agents/all", body=agents)
    for agent in agents:
        fake_server.respond("GET", f"/agents/{agent['agent_id']}", body=agent)
    fake_server.respond("GET", "/tasks/all", body=task_listing)


@pytest.fixture
async def session(client_sessions):
    return await connect_session(client_sessions)


async def _type(interpreter, *lines: str) -> None:
    with typed_input(*lines, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)


async def _list_tasks(session, capsys, *arguments: str) -> str:
    capsys.readouterr()
    interpreter = AgentsInterpreter(client_session=session, repl_state=ReplState())
    await _type(interpreter, " ".join(("task list", *arguments)))
    return capsys.readouterr().out


async def test_listing_all_agents_groups_tasks_and_names_agents_without_any(
    session, fake_server, capsys
):
    _serve(
        fake_server,
        [_agent("a-1", "Alpha"), _agent("a-2", "Beta"), _agent("a-3", "Gamma")],
        [
            _task("t-1", "a-1", "QUEUED"),
            _task("t-2", "a-1", "RUNNING"),
            _task("t-3", "a-3", "SUCCEEDED"),
        ],
    )

    shown = await _list_tasks(session, capsys)

    for text in ("Alpha", "Gamma", "t-1", "t-2", "t-3", "Beta"):
        assert text in shown
    # One listing for every agent, not one per agent.
    assert fake_server.calls("GET", "/tasks/all") == 1


async def test_no_agents_means_no_task_fetch(session, fake_server, capsys):
    _serve(fake_server, [], [])

    await _list_tasks(session, capsys)

    assert fake_server.calls("GET", "/tasks/all") == 0


_STATES = {
    "t-q": "QUEUED",
    "t-r": "RUNNING",
    "t-ok": "SUCCEEDED",
    "t-fail": "FAILED",
    "t-err": "ERRORED",
}


@pytest.mark.parametrize(
    ("flags", "shown_ids", "fetches"),
    [
        (["--queued"], {"t-q"}, 1),
        (["--running"], {"t-r"}, 1),
        (["--completed"], {"t-ok", "t-fail", "t-err"}, 1),
        (["--queued", "--completed"], {"t-q", "t-ok", "t-fail", "t-err"}, 1),
        # Two server-side filters, one fetch each.
        (["--queued", "--running"], {"t-q", "t-r"}, 2),
    ],
)
async def test_status_flags_show_only_matching_tasks(
    session, fake_server, capsys, flags, shown_ids, fetches
):
    _serve(
        fake_server,
        [_agent("a-1", "Alpha")],
        [_task(task_id, "a-1", state) for task_id, state in _STATES.items()],
    )

    shown = await _list_tasks(session, capsys, *flags)

    assert {task_id for task_id in _STATES if task_id in shown} == shown_ids
    assert fake_server.calls("GET", "/tasks/all") == fetches


async def test_a_task_that_moves_between_fetches_is_shown_once(
    session, fake_server, capsys
):
    # Queued when the queued tasks are fetched, running by the time running ones are.
    moving = _task("t-moving", "a-1", "QUEUED")

    async def task_listing():
        params = fake_server.bodies("GET", "/tasks/all")[-1]["params"]
        if params["status"] == "QUEUED":
            return [_task("t-q", "a-1", "QUEUED"), moving]
        return [{**moving, "status": {"state": "RUNNING", "error": None}}]

    fake_server.respond("GET", "/agents/all", body=[_agent("a-1", "Alpha")])
    fake_server.respond("GET", "/tasks/all", body=task_listing)

    shown = await _list_tasks(session, capsys, "--queued", "--running")

    assert "t-q" in shown
    assert shown.count("t-moving") == 1


async def test_one_agents_tasks_from_the_agents_prompt_and_its_own(
    session, fake_server, capsys
):
    agent = _agent("a-1", "Alpha")
    _serve(
        fake_server,
        [agent, _agent("a-2", "Beta")],
        [
            _task("t-q", "a-1", "QUEUED"),
            _task("t-r", "a-1", "RUNNING"),
            _task("t-ok", "a-1", "SUCCEEDED"),
            _task("t-other", "a-2", "QUEUED"),
        ],
    )

    shown = await _list_tasks(session, capsys, "a-1", "--queued", "--completed")
    assert "t-q" in shown and "t-ok" in shown
    assert "t-r" not in shown and "t-other" not in shown

    interact = InteractAgentInterpreter(
        client_session=session, repl_state=ReplState(), agent=agent
    )
    await _type(interact, "task list --running")
    shown = capsys.readouterr().out
    assert "t-r" in shown
    assert "t-q" not in shown and "t-other" not in shown
