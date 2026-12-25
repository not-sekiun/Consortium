import asyncio
import pathlib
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
from tests.server_tests.conftest import unused_port
from tests.tls_helpers import (
    PROVIDER_TLS_CA,
    PROVIDER_TLS_CERTIFICATE,
    PROVIDER_TLS_KEY,
    TLS_CERTIFICATE,
    TLS_KEY,
)

HELLO = pb2.ProviderEvent(
    hello=pb2.ProviderHello(provider_name="build-box", protocol_version="1.0")
)
HEARTBEAT = pb2.ProviderEvent(heartbeat=pb2.Heartbeat())

TOKEN_CONFIG = {
    "ssl": {"keyfile": TLS_KEY, "certfile": TLS_CERTIFICATE},
    "auth": {"mode": "token", "token": "secret"},
}
MTLS_CONFIG = {
    "ssl": {
        "keyfile": TLS_KEY,
        "certfile": TLS_CERTIFICATE,
        "client_ca_file": PROVIDER_TLS_CA,
    },
    "auth": {"mode": "mtls"},
}


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


# gRPC has one polling thread per process, which fails if the event loop it reports to has
# been closed. This keeps one loop open for the whole module instead of one per test.
@pytest.fixture(scope="module", autouse=True)
async def event_loop_of_module(anyio_backend):
    yield


# A channel that trusts the server, and has a certificate of its own if it is given one.
def _tls_channel(
    port: int, certificate: str | None = None, key: str | None = None
) -> grpc.aio.Channel:
    return grpc.aio.secure_channel(
        f"127.0.0.1:{port}",
        grpc.ssl_channel_credentials(
            root_certificates=pathlib.Path(TLS_CERTIFICATE).read_bytes(),
            private_key=pathlib.Path(key).read_bytes() if key else None,
            certificate_chain=(
                pathlib.Path(certificate).read_bytes() if certificate else None
            ),
        ),
    )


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
async def test_an_upload_that_sends_nothing_is_ended(start_server, open_channel):
    _, port = await start_server(heartbeat_timeout_seconds=0.2)
    upload = pb2_grpc.GeneratorBridgeStub(await open_channel(port)).UploadPayload()
    assert await upload.code() == grpc.StatusCode.DEADLINE_EXCEEDED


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
async def test_a_provider_with_the_token_can_connect(start_server):
    _, port = await start_server(**TOKEN_CONFIG)
    async with _tls_channel(port=port) as channel:
        stream = pb2_grpc.ProviderControlStub(channel).Connect(
            metadata=[("authorization", "Bearer secret")]
        )
        assert (await _welcome(stream)).session_id


# None of the calls sends a message, so they are refused before the server reads one.
@pytest.mark.anyio
@pytest.mark.parametrize(
    "metadata",
    [
        [],
        [("authorization", "Bearer wrong")],
        [("authorization", "Bearer ")],
        [("authorization", "secret")],
        [("authorization", "Basic secret")],
        [("token", "secret")],
    ],
    ids=["none", "wrong", "empty", "no-scheme", "wrong-scheme", "wrong-key"],
)
async def test_every_call_without_the_token_is_refused(start_server, metadata):
    _, port = await start_server(**TOKEN_CONFIG)
    async with _tls_channel(port=port) as channel, asyncio.timeout(5):
        listener_bridge = pb2_grpc.ListenerBridgeStub(channel)
        for call in (
            pb2_grpc.ProviderControlStub(channel).Connect(metadata=metadata),
            pb2_grpc.GeneratorBridgeStub(channel).UploadPayload(metadata=metadata),
            listener_bridge.RegisterAgent(
                pb2.RegisterAgentRequest(), metadata=metadata
            ),
            listener_bridge.GetNextTaskMessage(
                pb2.GetNextTaskMessageRequest(), metadata=metadata
            ),
            listener_bridge.SubmitTaskOutput(metadata=metadata),
        ):
            assert await call.code() == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.anyio
async def test_a_provider_with_a_signed_certificate_can_connect(start_server):
    _, port = await start_server(**MTLS_CONFIG)
    async with _tls_channel(
        port=port, certificate=PROVIDER_TLS_CERTIFICATE, key=PROVIDER_TLS_KEY
    ) as channel:
        stream = pb2_grpc.ProviderControlStub(channel).Connect()
        assert (await _welcome(stream)).session_id


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("certificate", "key"),
    [(None, None), (TLS_CERTIFICATE, TLS_KEY)],
    ids=["none", "other-authority"],
)
async def test_a_provider_without_a_signed_certificate_is_refused(
    start_server, certificate, key
):
    _, port = await start_server(**MTLS_CONFIG)
    async with _tls_channel(port=port, certificate=certificate, key=key) as channel:
        stream = pb2_grpc.ProviderControlStub(channel).Connect()
        assert await stream.code() == grpc.StatusCode.UNAVAILABLE


@pytest.mark.anyio
async def test_a_provider_without_tls_is_refused(start_server, connect):
    _, port = await start_server(**TOKEN_CONFIG)
    stream = await connect(port)
    assert await stream.code() == grpc.StatusCode.UNAVAILABLE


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
import asyncio, gc, pathlib, sys, time
import grpc
from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.grpc_server import start_grpc_server
from consortium.server.models.server_models import GrpcConfigModel
from tests.server_tests.conftest import make_server_services

async def main(port):
    services = await make_server_services(server_data_directory=pathlib.Path(sys.argv[2]))
    server = await start_grpc_server(
        grpc_config=GrpcConfigModel(local_port=port),
        remote_providers_service=services.remote_providers_service,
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
def test_a_process_that_served_grpc_can_exit(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-c",
            _END_WITH_PROVIDERS_CONNECTED,
            str(unused_port()),
            str(tmp_path),
        ],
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
