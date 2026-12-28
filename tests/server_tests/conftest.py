import asyncio
import hashlib
import io
import pathlib
import socket

import grpc
import pytest

from consortium.framework.agents import BaseAgentHandler
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskLaunchMessageModel,
)
from consortium.framework.agents.agent_outcomes import Success
from consortium.framework.agents.base_agent_capability import BaseAgentCapability
from consortium.server.grpc.generated import (
    provider_pb2 as pb2,
    provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.grpc_server import start_grpc_server
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    ExtensionsConfigModel,
    GrpcConfigModel,
    ServerConfigModel,
)
from consortium.server.server_services import ServerServices, build_server_services

HANDLER_LABEL = "tests.handlers.remote"
AGENT_TYPE = "remote_agent"

# More than one chunk, and too large to be kept in memory.
TASK_PAYLOAD = bytes(range(256)) * 4096
# A double cannot hold it.
LARGE_INTEGER = 2**53 + 1


# Sends an agent a payload, and reports the output that comes back.
class _EchoCapability(BaseAgentCapability):
    name = "echo"

    async def on_launch(
        self, task_launch_message: TaskLaunchMessageModel
    ) -> TaskLaunchMessageModel:
        return TaskLaunchMessageModel(
            task_id=task_launch_message.task_id,
            command=self.name,
            data={"large": LARGE_INTEGER},
            payload=await Payload.from_file_like(io.BytesIO(TASK_PAYLOAD)),
        )

    async def on_execute(self) -> Success:
        output = await self.recv_from_agent()
        digest = hashlib.sha256(await output.payload.read()).hexdigest()
        await self.event_logger.info(
            f"{output.message} {output.data} {digest} "
            f"{output.payload.filename} {output.payload.content_type}"
        )
        return Success(message="echoed")


class _PingCapability(BaseAgentCapability):
    name = "ping"


class _Handler(BaseAgentHandler):
    label = HANDLER_LABEL
    agent_type = AGENT_TYPE
    capabilities = {_EchoCapability, _PingCapability}


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# The services of a server without extensions, except for one agent handler.
async def make_server_services(server_data_directory: pathlib.Path) -> ServerServices:
    services = build_server_services(
        server_config=ServerConfigModel(
            extensions=ExtensionsConfigModel(disabled_types="all")
        ),
        logging_config=LoggingConfigModel(),
        log_color=False,
        server_data_directory=server_data_directory,
    )
    await services.extensions_service.load_extension(
        loaded=_Handler(), kind=services.agent_handler_kind
    )
    return services


@pytest.fixture
async def server_services(anyio_backend, tmp_path):
    services = await make_server_services(server_data_directory=tmp_path)
    await services.database_service.start()
    yield services
    await services.database_service.stop()


@pytest.fixture
def remote_providers_service(server_services):
    return server_services.remote_providers_service


@pytest.fixture
async def start_server(anyio_backend, remote_providers_service):
    servers = []

    async def start(**config) -> tuple[grpc.aio.Server, int]:
        port = unused_port()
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
async def open_channel(anyio_backend):
    channels = []

    async def open_one(port: int) -> grpc.aio.Channel:
        channels.append(grpc.aio.insecure_channel(f"127.0.0.1:{port}"))
        return channels[-1]

    yield open_one
    for channel in channels:
        await channel.close()


@pytest.fixture
def connect(open_channel):
    async def open_stream(port: int):
        return pb2_grpc.ProviderControlStub(await open_channel(port)).Connect()

    return open_stream


# A provider at the other end of a real connection.
class Provider:
    def __init__(self, channel: grpc.aio.Channel):
        self.channel = channel
        self.stream = pb2_grpc.ProviderControlStub(channel).Connect()

    async def send(self, **event) -> None:
        await self.stream.write(pb2.ProviderEvent(**event))

    async def receive(self, kind: str):
        async with asyncio.timeout(5):
            command = await self.stream.read()
        assert command is not grpc.aio.EOF
        assert command.WhichOneof("payload") == kind
        return getattr(command, kind)

    async def say_hello(self) -> None:
        await self.send(
            hello=pb2.ProviderHello(provider_name="build-box", protocol_version="1.0")
        )
        await self.receive("welcome")

    async def disconnect(self) -> None:
        await self.stream.done_writing()
        assert await self.stream.code() == grpc.StatusCode.OK
