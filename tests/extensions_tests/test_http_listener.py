import json
import socket
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from consortium.extensions.listeners.consortium.http.listener import Listener
from consortium.framework.object_exceptions import AgentRegistrationDeniedError

pytestmark = pytest.mark.anyio


# The listener is served for real; the service that it hands messages to is a stand-in.
@pytest.fixture
async def connected_agents_service():
    service = MagicMock()
    service.register = AsyncMock(
        return_value=SimpleNamespace(agent_id=uuid.uuid4())
    )
    service.submit_task_message = AsyncMock(return_value=True)
    return service


@pytest.fixture
async def client(connected_agents_service):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    listener = Listener(
        parameters={
            "local_host": "127.0.0.1",
            "local_port": port,
            "tasks_url_paths": ["/tasks"],
            "results_url_paths": ["/results"],
            "registration_url_paths": ["/register"],
        }
    )
    listener._services = SimpleNamespace(connected_agents=connected_agents_service)
    await listener.on_started()
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
            yield session
    finally:
        await listener.on_stopped()


_OUTPUT = {
    "task_id": str(uuid.uuid4()),
    "success": True,
    "data": {"name": "caf\udce9.txt"},
}


async def test_a_registration_with_unencodable_text_is_registered_readable(
    client, connected_agents_service
):
    response = await client.post(
        "/register", data=json.dumps({"agent_type": "eula", "hostname": "h\ud800"})
    )

    assert response.status == 200
    [call] = connected_agents_service.register.call_args_list
    # Escaped, as the test runner cannot report a text that has no encoding either.
    assert ascii(call.kwargs["registration_message"].hostname) == "'h?'"


@pytest.mark.parametrize("with_payload", [False, True])
async def test_a_result_with_unencodable_text_is_delivered_readable(
    client, connected_agents_service, with_payload
):
    if with_payload:
        body = aiohttp.FormData()
        body.add_field("json", json.dumps(_OUTPUT))
        body.add_field("payload", b"content", filename="payload")
        response = await client.post("/results", data=body, headers={"Cookie": "id"})
    else:
        response = await client.post("/results", json=_OUTPUT, headers={"Cookie": "id"})

    assert response.status == 200
    [call] = connected_agents_service.submit_task_message.call_args_list
    output = call.kwargs["task_output_message"]
    assert output.data == {"name": "caf?.txt"}
    if with_payload:
        assert await output.payload.read() == b"content"


# Whatever is wrong with a message, a prober gets the same answer.
@pytest.mark.parametrize("path", ["/register", "/results"])
@pytest.mark.parametrize(
    "body",
    [b"", b"{", b"\xff", b"[]", b'{"data": ' + b"[" * 200_000],
    ids=["empty", "cut-off", "not-text", "not-an-object", "too-deep"],
)
async def test_malformed_messages_get_an_empty_401(client, path, body):
    response = await client.post(
        path,
        data=body,
        headers={"Cookie": "id", "Content-Type": "application/json"},
    )

    assert (response.status, await response.read()) == (401, b"")


async def test_denied_registration_gets_an_empty_401(client, connected_agents_service):
    connected_agents_service.register.side_effect = AgentRegistrationDeniedError(
        agent_type="eula",
        hook_name="sandbox-gate",
        reason="Rejected sandbox host.",
    )

    response = await client.post("/register", json={"agent_type": "eula"})

    assert (response.status, await response.read()) == (401, b"")
