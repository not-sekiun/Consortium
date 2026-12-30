import asyncio

import pytest

from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input

pytestmark = pytest.mark.anyio


async def _type(session, interpreter_type, command: str) -> None:
    interpreter = interpreter_type(client_session=session, repl_state=ReplState())
    with typed_input(command, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)


@pytest.mark.parametrize(
    ("interpreter_type", "command", "path", "params"),
    [
        (
            AgentsInterpreter,
            "list --search dc01 --sort name --reverse --limit 5",
            "/agents",
            {"search": "dc01", "sort": "-name", "limit": 5},
        ),
        # `--reverse` alone reverses the default order.
        (
            ListenersInterpreter,
            "template list --search http --reverse",
            "/listener-templates",
            {"search": "http", "sort": "-label"},
        ),
        (
            HomeInterpreter,
            "asset list --search tool --sort name --limit 3",
            "/assets",
            {"search": "tool", "sort": "name", "limit": 3},
        ),
        (
            HomeInterpreter,
            "stage list --reverse",
            "/stages",
            {"sort": "-datetime_created"},
        ),
        (
            HomeInterpreter,
            "role list --search read --limit 2",
            "/roles",
            {"search": "read", "limit": 2},
        ),
        (
            HomeInterpreter,
            "remote_provider list --search lab --limit 2",
            "/remote-providers",
            {"search": "lab", "limit": 2},
        ),
        (HomeInterpreter, "channel list --limit 2", "/ws/channels", {"limit": 2}),
        (
            HomeInterpreter,
            "credential list --realm CORP --search svc --sort username --limit 2",
            "/credentials",
            {"realm": "CORP", "search": "svc", "sort": "username", "limit": 2},
        ),
        (
            AgentsInterpreter,
            "task list --search shell --reverse --limit 5",
            "/tasks",
            {"search": "shell", "sort": "-datetime_created", "limit": 5},
        ),
        (
            AgentsInterpreter,
            "task list --running --limit 5",
            "/tasks",
            {"status": "RUNNING", "limit": 5},
        ),
        (
            AgentsInterpreter,
            "task list --completed --search shell --reverse",
            "/tasks",
            {"search": "shell", "sort": "-datetime_created"},
        ),
    ],
)
async def test_list_options_are_sent_to_the_server(
    client_sessions, fake_server, interpreter_type, command, path, params
):
    session = await connect_session(client_sessions)

    await _type(session, interpreter_type, command)

    assert fake_server.bodies("GET", path)[-1]["params"] == params
