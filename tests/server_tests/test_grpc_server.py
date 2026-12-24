import asyncio
import socket
import subprocess
import sys

import grpc
import pytest

from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.grpc_server import start_grpc_server
from consortium.server.models.server_models import GrpcConfigModel
from consortium.server.services.remote_providers_service import RemoteProvidersService

HELLO = pb2.ProviderEvent(
    hello=pb2.ProviderHello(provider_name="build-box", protocol_version="1.0")
)
HEARTBEAT = pb2.ProviderEvent(heartbeat=pb2.Heartbeat())


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


# gRPC has one polling thread per process, which fails if the event loop it reports to has
# been closed. This keeps one loop open for the whole module instead of one per test.
@pytest.fixture(scope="module", autouse=True)
async def event_loop_of_module(anyio_backend):
    yield


def _unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def remote_providers_service():
    return RemoteProvidersService()


@pytest.fixture
async def start_server(anyio_backend, remote_providers_service):
    servers = []

    async def start(**config) -> tuple[grpc.aio.Server, int]:
        port = _unused_port()
        server = await start_grpc_server(
            grpc_config=GrpcConfigModel(local_port=port, **config),
            remote_providers_service=remote_providers_service,
        )
        servers.append(server)
        return server, port

    yield start
    for server in servers:
        await server.stop(grace=None)


@pytest.fixture
async def connect(anyio_backend):
    channels = []

    async def open_stream(port: int):
        channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
        channels.append(channel)
        return pb2_grpc.ProviderControlStub(channel).Connect()

    yield open_stream
    for channel in channels:
        await channel.close()


async def _welcome(stream) -> pb2.Welcome:
    await stream.write(HELLO)
    return (await stream.read()).welcome


# A provider can see that its stream has ended just before the server removes its session.
async def _wait_for_sessions(service: RemoteProvidersService, expected: list) -> None:
    async with asyncio.timeout(5):
        while service.get_all_remote_provider_sessions() != expected:
            await asyncio.sleep(0.01)


@pytest.mark.anyio
async def test_a_provider_is_listed_while_it_is_connected(
    start_server, connect, remote_providers_service
):
    _, port = await start_server(heartbeat_timeout_seconds=20)
    streams = [await connect(port), await connect(port)]

    welcomes = [await _welcome(stream) for stream in streams]

    sessions = remote_providers_service.get_all_remote_provider_sessions()
    assert [str(session.session_id) for session in sessions] == [
        welcome.session_id for welcome in welcomes
    ]
    assert welcomes[0].session_id != welcomes[1].session_id
    assert welcomes[0].heartbeat_timeout_seconds == 20
    assert sessions[0].provider_name == "build-box"
    assert sessions[0].protocol_version == "1.0"
    assert "127.0.0.1" in sessions[0].remote_address

    await streams[0].done_writing()
    assert await streams[0].code() == grpc.StatusCode.OK
    await _wait_for_sessions(remote_providers_service, expected=[sessions[1]])

    # A provider that goes away without ending its stream.
    streams[1].cancel()
    await _wait_for_sessions(remote_providers_service, expected=[])


@pytest.mark.anyio
async def test_heartbeats_keep_a_provider_connected(
    start_server, connect, remote_providers_service
):
    _, port = await start_server(heartbeat_timeout_seconds=0.5)
    stream = await connect(port)
    await _welcome(stream)
    (session,) = remote_providers_service.get_all_remote_provider_sessions()

    for _ in range(8):
        await asyncio.sleep(0.1)
        await stream.write(HEARTBEAT)
    assert remote_providers_service.get_all_remote_provider_sessions() == [session]
    assert session.datetime_last_seen > session.datetime_connected

    assert await stream.code() == grpc.StatusCode.DEADLINE_EXCEEDED
    await _wait_for_sessions(remote_providers_service, expected=[])


@pytest.mark.anyio
async def test_a_provider_that_never_says_hello_is_disconnected(start_server, connect):
    _, port = await start_server(heartbeat_timeout_seconds=0.2)
    stream = await connect(port)
    assert await stream.code() == grpc.StatusCode.DEADLINE_EXCEEDED


@pytest.mark.anyio
@pytest.mark.parametrize(
    "event",
    [
        HEARTBEAT,
        pb2.ProviderEvent(),
        pb2.ProviderEvent(hello=pb2.ProviderHello(protocol_version="2.0")),
        pb2.ProviderEvent(hello=pb2.ProviderHello(protocol_version="10.0")),
        pb2.ProviderEvent(hello=pb2.ProviderHello()),
    ],
    ids=["not-hello", "empty", "newer-version", "version-prefix", "no-version"],
)
async def test_a_bad_first_event_is_refused(
    start_server, connect, remote_providers_service, event
):
    _, port = await start_server()
    stream = await connect(port)
    await stream.write(event)
    assert await stream.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert remote_providers_service.get_all_remote_provider_sessions() == []


@pytest.mark.anyio
async def test_a_second_hello_ends_the_connection(
    start_server, connect, remote_providers_service
):
    _, port = await start_server()
    stream = await connect(port)
    await _welcome(stream)
    await stream.write(HELLO)
    assert await stream.code() == grpc.StatusCode.FAILED_PRECONDITION
    await _wait_for_sessions(remote_providers_service, expected=[])


@pytest.mark.anyio
async def test_stopping_the_server_disconnects_providers(
    start_server, connect, remote_providers_service
):
    server, port = await start_server()
    stream = await connect(port)
    await _welcome(stream)

    async with asyncio.timeout(5):
        await server.stop(grace=0.1)

    assert await stream.code() != grpc.StatusCode.OK
    await _wait_for_sessions(remote_providers_service, expected=[])


_END_WITH_PROVIDERS_CONNECTED = """
import asyncio, gc, sys, time
import grpc
from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.grpc_server import start_grpc_server
from consortium.server.models.server_models import GrpcConfigModel
from consortium.server.services.remote_providers_service import RemoteProvidersService

async def main(port):
    server = await start_grpc_server(
        grpc_config=GrpcConfigModel(local_port=port),
        remote_providers_service=RemoteProvidersService(),
    )
    hello = pb2.ProviderHello(provider_name="build-box", protocol_version="1.0")
    for _ in range(10):
        channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
        stream = pb2_grpc.ProviderControlStub(channel).Connect()
        await stream.write(pb2.ProviderEvent(hello=hello))
        await stream.read()
        streams.append(stream)

streams = []
asyncio.run(main(int(sys.argv[1])))
# gRPC delivers its last events to the closed loop before its objects are collected.
time.sleep(0.3)
streams.clear()
gc.collect()
"""


# Needs a process of its own, because it hangs on Windows when this is broken.
def test_a_process_that_served_grpc_can_exit():
    subprocess.run(
        [sys.executable, "-c", _END_WITH_PROVIDERS_CONNECTED, str(_unused_port())],
        timeout=20,
        check=True,
        capture_output=True,
    )


@pytest.mark.anyio
async def test_a_port_in_use_is_an_error(start_server, remote_providers_service):
    _, port = await start_server()
    with pytest.raises(RuntimeError):
        await start_grpc_server(
            grpc_config=GrpcConfigModel(local_port=port),
            remote_providers_service=remote_providers_service,
        )


@pytest.mark.anyio
async def test_the_server_can_listen_on_ipv6(start_server):
    try:
        with socket.socket(socket.AF_INET6) as sock:
            sock.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 is not available.")
    _, port = await start_server(local_host="::1")
    async with grpc.aio.insecure_channel(f"[::1]:{port}") as channel:
        stream = pb2_grpc.ProviderControlStub(channel).Connect()
        assert (await _welcome(stream)).session_id
