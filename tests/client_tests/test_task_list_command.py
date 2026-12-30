import asyncio
import uuid

import pytest

from consortium.api.models.agent_models import AgentModel
from consortium.api.models.task_models import TaskModel
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# `task list`, typed at the agents prompt and at one agent's prompt, against an
# in-memory server whose task route filters by the agent_id and status it is sent.
# Checks are on which tasks the user is shown and how many listings were fetched.

_DATETIME = "2026-01-01T00:00:00+00:00"


# Agents and tasks are named by short labels; their IDs are UUIDs derived from them.
def _id(label: str) -> str:
    return str(uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_OID, label).bytes, version=4))


def _agent(label: str, name: str) -> dict:
    return wire_payload(
        AgentModel,
        agent_id=_id(label),
        name=name,
        agent_type="TestAgent",
        capabilities={},
        endpoint="10.0.0.1",
        datetime_last_checked_in=_DATETIME,
        status="ACTIVE",
    )


def _task(
    label: str, agent_label: str, state: str, datetime_created: str = _DATETIME
) -> dict:
    return wire_payload(
        TaskModel,
        task_id=_id(label),
        agent_id=_id(agent_label),
        command="shell",
        arguments={"command": "whoami", "timeout": 10},
        status={"state": state, "error": None},
        datetime_created=datetime_created,
        datetime_started=_DATETIME,
    )


def _serve(fake_server, agents: list[dict], tasks: list[dict]) -> None:
    async def task_listing():
        params = fake_server.bodies("GET", "/tasks")[-1].get("params") or {}
        return [
            task
            for task in tasks
            if params.get("agent_id", task["agent_id"]) == task["agent_id"]
            and params.get("status", task["status"]["state"]) == task["status"]["state"]
        ]

    fake_server.respond("GET", "/agents", body=agents)
    for agent in agents:
        fake_server.respond("GET", f"/agents/{agent['agent_id']}", body=agent)
    fake_server.respond("GET", "/tasks", body=task_listing)


@pytest.fixture
async def session(client_sessions):
    return await connect_session(client_sessions)


async def _type(interpreter, *lines: str) -> None:
    with typed_input(*lines, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)


async def _list_tasks(session, terminal, *arguments: str) -> str:
    terminal.export_text()
    interpreter = AgentsInterpreter(client_session=session, repl_state=ReplState())
    await _type(interpreter, " ".join(("task list --full-id", *arguments)))
    return terminal.export_text()


async def test_listing_all_agents_groups_tasks_and_names_agents_without_any(
    session, fake_server, terminal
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

    shown = await _list_tasks(session, terminal)

    for text in ("Alpha", "Gamma", "Beta", *map(_id, ("t-1", "t-2", "t-3"))):
        assert text in shown
    # One listing for every agent, not one per agent.
    assert fake_server.calls("GET", "/tasks") == 1


async def test_a_limited_search_without_matches_says_so(session, fake_server, terminal):
    _serve(fake_server, [_agent("a-1", "Alpha")], [])

    shown = await _list_tasks(session, terminal, "--search nothing --limit 3")

    assert "No tasks found" in shown
    assert "Alpha" in shown


async def test_the_start_of_a_removed_agents_id_asks_for_the_whole_one(
    session, fake_server, terminal
):
    _serve(fake_server, [], [_task("t-hist", "old-agent", "SUCCEEDED")])

    shown = await _list_tasks(session, terminal, _id("old-agent")[:8])

    assert "whole ID" in shown
    assert fake_server.calls("GET", "/tasks") == 0


async def test_no_agents_still_fetches_and_displays_historical_tasks(
    session, fake_server, terminal
):
    # Durable tasks survive server restarts and agent removal, so `task list` must
    # still query `/tasks` when no agents are currently connected.
    _serve(fake_server, [], [])
    empty_output = await _list_tasks(session, terminal)
    assert "No tasks to list" in empty_output
    assert fake_server.calls("GET", "/tasks") == 1

    _serve(fake_server, [], [_task("t-hist", "old-agent", "SUCCEEDED")])
    shown = await _list_tasks(session, terminal)
    assert _id("t-hist") in shown
    assert _id("old-agent") in shown
    assert "Disconnected / Historical Agent" in shown


async def test_an_agents_tasks_are_listed_without_permission_to_read_the_agent(
    session, fake_server, terminal
):
    _serve(fake_server, [], [_task("t-1", "a-1", "SUCCEEDED")])
    agent_id = _id("a-1")
    fake_server.fail("GET", f"/agents/{agent_id}", 403, "FORBIDDEN_ERROR", "Forbidden")

    shown = await _list_tasks(session, terminal, agent_id)

    assert _id("t-1") in shown
    assert "Unknown Agent" in shown


async def test_all_tasks_are_listed_without_permission_to_read_agents(
    session, fake_server, terminal
):
    _serve(
        fake_server,
        [],
        [_task("t-1", "a-1", "SUCCEEDED"), _task("t-2", "a-2", "RUNNING")],
    )
    fake_server.fail("GET", "/agents", 403, "FORBIDDEN_ERROR", "Forbidden")

    shown = await _list_tasks(session, terminal)

    for label in ("t-1", "a-1", "t-2", "a-2"):
        assert _id(label) in shown
    assert "Unknown Agent" in shown


async def test_a_removed_agents_tasks_can_be_listed_by_its_id_from_both_prompts(
    session, fake_server, terminal
):
    agent = _agent("a-1", "Alpha")
    _serve(
        fake_server,
        [agent],
        [_task("t-hist", "old-agent", "SUCCEEDED"), _task("t-1", "a-1", "SUCCEEDED")],
    )
    old_agent_id = _id("old-agent")
    fake_server.respond(
        "GET",
        f"/agents/{old_agent_id}",
        status=404,
        body={"code": "AGENT_NOT_FOUND_ERROR", "message": "not found", "detail": None},
    )

    for interpreter in (
        AgentsInterpreter(client_session=session, repl_state=ReplState()),
        InteractAgentInterpreter(
            client_session=session,
            repl_state=ReplState(),
            agent=AgentModel.model_validate(agent),
        ),
    ):
        terminal.export_text()
        await _type(interpreter, f"task list --full-id {old_agent_id}")
        shown = terminal.export_text()
        assert _id("t-hist") in shown
        assert _id("t-1") not in shown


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
    session, fake_server, terminal, flags, shown_ids, fetches
):
    _serve(
        fake_server,
        [_agent("a-1", "Alpha")],
        [_task(task_id, "a-1", state) for task_id, state in _STATES.items()],
    )

    shown = await _list_tasks(session, terminal, *flags)

    assert {label for label in _STATES if _id(label) in shown} == shown_ids
    # The request list says which listing was extra or missing if this ever fails.
    assert fake_server.calls("GET", "/tasks") == fetches, fake_server.bodies(
        "GET", "/tasks"
    )


# The server takes one status at a time, so several are put together by the client.
@pytest.mark.parametrize(
    ("flags", "shown_labels"),
    [
        ("--queued --running", ["t-q1", "t-r2", "t-q3", "t-r4"]),
        ("--queued --running --reverse --limit 3", ["t-r4", "t-q3", "t-r2"]),
        ("--completed --reverse --limit 1", ["t-ok6"]),
        ("--completed --limit 1", ["t-ok5"]),
    ],
)
async def test_tasks_of_several_statuses_are_sorted_and_limited_together(
    session, fake_server, terminal, flags, shown_labels
):
    tasks = [
        _task(label, "a-1", state, datetime_created=f"2026-01-0{label[-1]}T00:00:00Z")
        for label, state in (
            ("t-q1", "QUEUED"),
            ("t-r2", "RUNNING"),
            ("t-q3", "QUEUED"),
            ("t-r4", "RUNNING"),
            ("t-ok5", "SUCCEEDED"),
            ("t-ok6", "SUCCEEDED"),
        )
    ]

    async def task_listing():
        params = fake_server.bodies("GET", "/tasks")[-1]["params"] or {}
        matching = [
            task
            for task in tasks
            if params.get("status") in (None, task["status"]["state"])
        ]
        if params.get("sort") == "-datetime_created":
            matching.reverse()
        return matching[: params.get("limit")]

    fake_server.respond("GET", "/agents", body=[_agent("a-1", "Alpha")])
    fake_server.respond("GET", "/tasks", body=task_listing)

    shown = await _list_tasks(session, terminal, flags)

    positions = {
        task["task_id"]: shown.index(task["task_id"])
        for task in tasks
        if task["task_id"] in shown
    }
    assert sorted(positions, key=positions.__getitem__) == [
        _id(label) for label in shown_labels
    ]


async def test_a_task_that_moves_between_fetches_is_shown_once(
    session, fake_server, terminal
):
    # Queued when the queued tasks are fetched, running by the time running ones are.
    moving = _task("t-moving", "a-1", "QUEUED")

    async def task_listing():
        params = fake_server.bodies("GET", "/tasks")[-1]["params"]
        if params["status"] == "QUEUED":
            return [_task("t-q", "a-1", "QUEUED"), moving]
        return [{**moving, "status": {"state": "RUNNING", "error": None}}]

    fake_server.respond("GET", "/agents", body=[_agent("a-1", "Alpha")])
    fake_server.respond("GET", "/tasks", body=task_listing)

    shown = await _list_tasks(session, terminal, "--queued", "--running")

    assert _id("t-q") in shown
    assert shown.count(_id("t-moving")) == 1


async def test_one_agents_tasks_from_the_agents_prompt_and_its_own(
    session, fake_server, terminal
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

    shown = await _list_tasks(session, terminal, _id("a-1"), "--queued", "--completed")
    assert _id("t-q") in shown and _id("t-ok") in shown
    assert _id("t-r") not in shown and _id("t-other") not in shown

    interact = InteractAgentInterpreter(
        client_session=session,
        repl_state=ReplState(),
        agent=AgentModel.model_validate(agent),
    )
    await _type(interact, "task list --full-id --running")
    shown = terminal.export_text()
    assert _id("t-r") in shown
    assert _id("t-q") not in shown and _id("t-other") not in shown
