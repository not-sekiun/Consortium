import pathlib
import socket
from types import SimpleNamespace

import grpc
import pytest

from consortium.framework.agents import BaseAgentHandler
from consortium.server.database.engine import create_session_factory
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.grpc.generated import generator_provider_pb2_grpc as pb2_grpc
from consortium.server.grpc.grpc_server import start_grpc_server
from consortium.server.models.repository_models import (
    PersistentPayloadDataModel,
    RepositoryName,
)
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
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.services.remote_providers_service import RemoteProvidersService
from consortium.server.services.repository_service import RepositoryService
from tests.database_helpers import create_in_memory_test_engine
from tests.services_tests.conftest import RecordingEventsService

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
async def make_remote_provider_services(
    engine, payloads_directory: pathlib.Path
) -> SimpleNamespace:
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
    payloads = PayloadsService(
        events_service=RecordingEventsService(),
        repository_service=RepositoryService(
            repository_directory_path=payloads_directory,
            repository_database=RepositoryDatabase(
                session_factory=create_session_factory(engine=engine)
            ),
            repository_name=RepositoryName.PAYLOADS,
            data_model=PersistentPayloadDataModel,
        ),
        agent_templates_service=templates,
    )
    return SimpleNamespace(
        templates=templates,
        payloads=payloads,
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
async def remote_provider_services(anyio_backend, tmp_path):
    engine = await create_in_memory_test_engine()
    yield await make_remote_provider_services(
        engine=engine, payloads_directory=tmp_path
    )
    await engine.dispose()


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
