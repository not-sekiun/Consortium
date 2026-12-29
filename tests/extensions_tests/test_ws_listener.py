import asyncio
import json
import socket
import struct
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from consortium.extensions.listeners.consortium.ws.listener import Listener
from consortium.extensions.listeners.consortium.ws.listener_template import (
    ListenerTemplate,
)
from consortium.framework.agents import (
    Payload,
    TaskLaunchMessageModel,
)
from consortium.framework.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplateOptionValueValidationError,
    ListenerTemplateValidatingFunctionError,
)
from consortium.framework.object_exceptions import (
    AgentRegistrationDeniedError,
    AgentTypeResolutionError,
)
from tests.extension_services_helpers import make_extension_services

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_ws_listener_template_validation_and_endpoint():
    template = ListenerTemplate()
    template._services = make_extension_services()

    listener = template.create_listener(
        parameters={"local_host": "127.0.0.1", "local_port": 8443}
    )
    assert listener.endpoint == "ws://127.0.0.1:8443"
    assert listener.parameters["ws_url_paths"] == ["/ws"]

    ipv6_listener = template.create_listener(
        parameters={"local_host": "::1", "local_port": 8443}
    )
    assert ipv6_listener.endpoint == "ws://[::1]:8443"

    with pytest.raises(ListenerTemplateOptionValueValidationError):
        template.create_listener(parameters={"heartbeat": -1.0})

    with pytest.raises(ListenerTemplateOptionValueValidationError):
        template.create_listener(parameters={"ws_url_paths": []})

    with pytest.raises(ListenerTemplateValidatingFunctionError):
        template.create_listener(
            parameters={"staging_url_path_prefixes": ["/stage", "/stage/"]}
        )


async def test_ws_listener_registration_push_and_binary_results():
    port = _free_port()
    agent_id = uuid.uuid4()
    launch_queue: asyncio.Queue = asyncio.Queue()
    submitted: list = []
    submitted_event = asyncio.Event()

    async def _drain(agent_id):
        while True:
            yield await launch_queue.get()

    async def _submit(agent_id, task_output_message):
        submitted.append((agent_id, task_output_message))
        submitted_event.set()
        return True

    connected_agents = MagicMock()
    connected_agents.register = AsyncMock(
        return_value=SimpleNamespace(agent_id=agent_id)
    )
    connected_agents.drain_task_messages_sequential = MagicMock(side_effect=_drain)
    connected_agents.submit_task_message = AsyncMock(side_effect=_submit)

    listener = Listener(
        parameters={
            "local_host": "127.0.0.1",
            "local_port": port,
            "ws_url_paths": ["/ws"],
            "heartbeat": 0.0,
            "enable_staging": False,
            "staging_url_path_prefixes": ["/stage"],
        }
    )
    listener._services = SimpleNamespace(connected_agents=connected_agents)
    await listener.on_started()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
                await ws.send_str(
                    json.dumps({"agent_type": "eula_multi", "hostname": "ws-host"})
                )
                reg_resp = await ws.receive_json()
                assert reg_resp == {"agent_id": str(agent_id)}

                # 1. Server pushes a JSON-only TaskLaunchMessage as a TEXT frame.
                task_id_1 = uuid.uuid4()
                await launch_queue.put(
                    TaskLaunchMessageModel(
                        task_id=task_id_1,
                        command="pwd",
                        arguments={},
                        data={},
                    )
                )
                msg = await ws.receive(timeout=5)
                assert msg.type == aiohttp.WSMsgType.TEXT
                pushed = json.loads(msg.data)
                assert pushed["task_id"] == str(task_id_1)
                assert pushed["command"] == "pwd"

                # Agent replies with a TEXT result frame.
                await ws.send_str(
                    json.dumps(
                        {
                            "task_id": str(task_id_1),
                            "success": True,
                            "message": "/tmp",
                            "data": {},
                        }
                    )
                )
                await asyncio.wait_for(submitted_event.wait(), timeout=5)
                assert submitted[-1][1].message == "/tmp"
                assert submitted[-1][1].payload is None

                # 2. Server pushes a TaskLaunchMessage with binary payload as a BINARY frame.
                submitted_event.clear()
                task_id_2 = uuid.uuid4()
                await launch_queue.put(
                    TaskLaunchMessageModel(
                        task_id=task_id_2,
                        command="upload",
                        arguments={},
                        data={"chunk": 1},
                        payload=Payload.from_bytes(b"\x00\x01\x02hello"),
                    )
                )
                bin_msg = await ws.receive(timeout=5)
                assert bin_msg.type == aiohttp.WSMsgType.BINARY
                json_len = struct.unpack(">I", bin_msg.data[:4])[0]
                pushed_meta = json.loads(bin_msg.data[4 : 4 + json_len].decode("utf-8"))
                pushed_payload = bin_msg.data[4 + json_len :]
                assert pushed_meta["task_id"] == str(task_id_2)
                assert pushed_payload == b"\x00\x01\x02hello"

                # Agent replies with a BINARY envelope frame.
                out_json = json.dumps(
                    {
                        "task_id": str(task_id_2),
                        "success": True,
                        "message": "",
                        "data": {"type": "chunk"},
                    }
                ).encode("utf-8")
                await ws.send_bytes(
                    struct.pack(">I", len(out_json)) + out_json + b"bin-reply-data"
                )
                await asyncio.wait_for(submitted_event.wait(), timeout=5)
                assert await submitted[-1][1].payload.read() == b"bin-reply-data"
    finally:
        await listener.on_stopped()


@pytest.mark.parametrize(
    "reg_error",
    [
        AgentTypeResolutionError._due_to_agent_type_not_found_error("unknown"),
        AgentRegistrationDeniedError(
            agent_type="eula_multi",
            hook_name="sandbox-gate",
            reason="blocked by hook",
        ),
    ],
)
async def test_ws_listener_rejects_invalid_or_denied_registration(reg_error):
    port = _free_port()
    connected_agents = MagicMock()
    connected_agents.register = AsyncMock(side_effect=reg_error)

    listener = Listener(
        parameters={
            "local_host": "127.0.0.1",
            "local_port": port,
            "ws_url_paths": ["/ws"],
            "heartbeat": 0.0,
            "enable_staging": False,
            "staging_url_path_prefixes": ["/stage"],
        }
    )
    listener._services = SimpleNamespace(connected_agents=connected_agents)
    await listener.on_started()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
                await ws.send_str(json.dumps({"agent_type": "unknown"}))
                msg = await ws.receive(timeout=5)
                assert msg.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSED,
                )
                assert ws.close_code == 4401
    finally:
        await listener.on_stopped()
