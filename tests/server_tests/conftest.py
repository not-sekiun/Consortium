import pathlib
import socket
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import grpc
import pytest

from consortium.framework.agents import BaseAgentHandler
from consortium.server.grpc.generated import generator_provider_pb2_grpc as pb2_grpc
from consortium.server.grpc.grpc_server import start_grpc_server
from consortium.server.models.server_models import GrpcConfigModel
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.extensions.extension_registry import ExtensionRegistry
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.agent_template_kind import (
    AgentTemplateKind,
)
from consortium.server.services.release_service import ReleaseService
from consortium.server.services.remote_providers_service import RemoteProvidersService

HANDLER_LABEL = "tests.handlers.remote"
AGENT_TYPE = "remote_agent"


class _Handler(BaseAgentHandler):
    label = HANDLER_LABEL
    agent_type = AGENT_TYPE


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# The remote providers service over the services it uses, with one agent handler loaded.
# Payloads need a repository, which no test here gets as far as.
async def make_remote_provider_services() -> SimpleNamespace:
    registry = ExtensionRegistry()
    handler_kind = AgentHandlerKind()
    handler = _Handler()
    await registry.reserve(
        kind=handler_kind,
        extension=handler,
        validate_dependencies=lambda extension, loaded: None,
    )
    await registry.commit(label=HANDLER_LABEL, loaded=handler)
    templates = AgentTemplatesService(
        extension_registry=registry,
        agent_template_kind=AgentTemplateKind(
            extension_registry=registry, agent_handler_kind=handler_kind
        ),
    )
    payloads = MagicMock(spec=["reserve_resource_id"])
    payloads.reserve_resource_id.side_effect = uuid.uuid4
    return SimpleNamespace(
        templates=templates,
        providers=RemoteProvidersService(
            release_service=ReleaseService(
                release_json_file=pathlib.Path(__file__).parents[2]
                / "data"
                / "release.json"
            ),
            agent_handlers_service=AgentHandlersService(
                extension_registry=registry, agent_handler_kind=handler_kind
            ),
            agent_templates_service=templates,
            payloads_service=payloads,
        ),
    )


@pytest.fixture
async def remote_provider_services(anyio_backend):
    return await make_remote_provider_services()


@pytest.fixture
def remote_providers_service(remote_provider_services):
    return remote_provider_services.providers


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
async def connect(anyio_backend):
    channels = []

    async def open_stream(port: int):
        channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
        channels.append(channel)
        return pb2_grpc.ProviderControlStub(channel).Connect()

    yield open_stream
    for channel in channels:
        await channel.close()
