import io
import json
import pathlib
import socket
import uuid
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from consortium.api.models.enums import EventType, StageSourceType
from consortium.extensions.listeners.consortium.http.listener import Listener
from consortium.extensions.listeners.consortium.http.listener_template import (
    ListenerTemplate,
)
from consortium.framework.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplateOptionValueValidationError,
    ListenerTemplateValidatingFunctionError,
)
from consortium.framework.object_exceptions import AgentRegistrationDeniedError
from consortium.server.database.engine import create_session_factory
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.models.repository_models import RepositoryName
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.services.staging_service import StagingService
from consortium.server.services.user_accounts_service import UserAccountsService
from tests.database_helpers import create_in_memory_test_engine
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import RecordingEventsService

pytestmark = pytest.mark.anyio


# The listener is served for real; the service that it hands messages to is a stand-in.
@pytest.fixture
async def connected_agents_service():
    service = MagicMock()
    service.register = AsyncMock(return_value=SimpleNamespace(agent_id=uuid.uuid4()))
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
            "enable_staging": False,
            "staging_url_path_prefixes": ["/stage"],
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


# ---- Staging ----


@pytest.fixture
async def staging_stack(tmp_path: pathlib.Path):
    engine = await create_in_memory_test_engine()
    session_factory = create_session_factory(engine=engine)
    repo_db = RepositoryDatabase(session_factory=session_factory)
    events_service = RecordingEventsService()

    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    assets_repo = RepositoryService(
        repository_directory_path=assets_dir,
        repository_database=repo_db,
        repository_name=RepositoryName.ASSETS,
    )
    assets_service = AssetsService(
        events_service=events_service,
        repository_service=assets_repo,
        user_accounts_service=MagicMock(spec=UserAccountsService),
    )

    payloads_dir = tmp_path / "payloads"
    payloads_dir.mkdir()
    payloads_repo = RepositoryService(
        repository_directory_path=payloads_dir,
        repository_database=repo_db,
        repository_name=RepositoryName.PAYLOADS,
    )
    payloads_service = PayloadsService(
        events_service=events_service,
        repository_service=payloads_repo,
        agent_templates_service=MagicMock(),
    )

    listeners_service = MagicMock()
    known_listener_ids: set[uuid.UUID] = set()
    listeners_service.get.side_effect = lambda listener_id: (
        SimpleNamespace(listener_id=listener_id)
        if uuid.UUID(str(listener_id)) in known_listener_ids
        else (_ for _ in ()).throw(AssertionError(f"Unexpected listener {listener_id}"))
    )

    staging_service = StagingService(
        payloads_service=payloads_service,
        assets_service=assets_service,
        listeners_service=listeners_service,
        events_service=events_service,
        stages_database=StagesDatabase(
            session_factory=create_session_factory(engine=engine)
        ),
    )

    try:
        yield SimpleNamespace(
            assets_service=assets_service,
            staging_service=staging_service,
            events_service=events_service,
            known_listener_ids=known_listener_ids,
        )
    finally:
        await engine.dispose()


async def _start_http_listener(
    staging_service: StagingService,
    connected_agents_service,
    enable_staging: bool,
    staging_url_path_prefixes: list[str],
):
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
            "enable_staging": enable_staging,
            "staging_url_path_prefixes": staging_url_path_prefixes,
        }
    )
    listener._services = SimpleNamespace(
        connected_agents=connected_agents_service,
        staging=staging_service,
    )
    await listener.on_started()
    return listener, port


def test_listener_template_staging_options_and_prefix_validation():
    template = ListenerTemplate()
    template._services = make_extension_services()
    base_params = {
        "local_host": "127.0.0.1",
        "local_port": 8080,
        "tasks_url_paths": ["/tasks"],
        "results_url_paths": ["/results"],
        "registration_url_paths": ["/register"],
    }

    default_listener = template.create_listener(parameters=base_params)
    assert default_listener.parameters["enable_staging"] is False
    assert default_listener.parameters["staging_url_path_prefixes"] == ["/stage"]

    multi_listener = template.create_listener(
        parameters={
            **base_params,
            "enable_staging": True,
            "staging_url_path_prefixes": ["/", "/stage", "/static/assets/"],
        }
    )
    assert multi_listener.parameters["enable_staging"] is True
    assert multi_listener.parameters["staging_url_path_prefixes"] == [
        "/",
        "/stage",
        "/static/assets/",
    ]

    with pytest.raises(ListenerTemplateValidatingFunctionError):
        template.create_listener(
            parameters={
                **base_params,
                "enable_staging": True,
                "staging_url_path_prefixes": ["/stage", "/stage/"],
            }
        )

    with pytest.raises(ListenerTemplateOptionValueValidationError):
        template.create_listener(
            parameters={
                **base_params,
                "enable_staging": True,
                "staging_url_path_prefixes": [],
            }
        )


async def test_staging_disabled_does_not_expose_stage_routes(
    staging_stack, connected_agents_service
):
    asset = await staging_stack.assets_service.create_file(
        content=b"stage-bytes",
        name="agent.bin",
    )
    stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="bootstrap",
    )

    listener, port = await _start_http_listener(
        staging_service=staging_stack.staging_service,
        connected_agents_service=connected_agents_service,
        enable_staging=False,
        staging_url_path_prefixes=["/stage"],
    )
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
            response = await session.get("/stage/bootstrap")
            assert response.status == 404
    finally:
        await listener.on_stopped()

    stage = await staging_stack.staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0


async def test_staging_serves_stage_across_multiple_prefixes_and_identifiers(
    staging_stack, connected_agents_service
):
    payload_bytes = b"ELF-stage-binary-" * 8192
    asset = await staging_stack.assets_service.create_file(
        content=payload_bytes,
        name="stage.bin",
    )
    stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="v1/agent.bin",
    )

    listener, port = await _start_http_listener(
        staging_service=staging_stack.staging_service,
        connected_agents_service=connected_agents_service,
        enable_staging=True,
        staging_url_path_prefixes=["/stage", "/static/assets/"],
    )
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
            for url in (
                "/stage/v1/agent.bin",
                "/static/assets/v1/agent.bin",
                f"/stage/{stage.stage_id}",
            ):
                response = await session.get(url)
                body = await response.read()
                assert response.status == 200
                assert body == payload_bytes
                assert response.headers["Content-Length"] == str(len(payload_bytes))
                assert response.headers["Content-Type"]
    finally:
        await listener.on_stopped()

    stage = await staging_stack.staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 3
    served_events = staging_stack.events_service.events_of_type(EventType.STAGE_SERVED)
    assert len(served_events) == 3
    assert served_events[0].data["listener_id"] == str(listener.listener_id)
    assert served_events[0].data["metadata"] == {"remote_ip": "127.0.0.1"}


async def test_staging_root_prefix_serves_stages_without_shadowing_core_routes(
    staging_stack, connected_agents_service
):
    connected_agents_service.get_next_task_message_sequential = AsyncMock(
        return_value=None
    )
    asset = await staging_stack.assets_service.create_file(
        content=b"root-stage",
        name="root.bin",
    )
    await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="drop.bin",
    )
    shadow_stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="tasks",
    )

    listener, port = await _start_http_listener(
        staging_service=staging_stack.staging_service,
        connected_agents_service=connected_agents_service,
        enable_staging=True,
        staging_url_path_prefixes=["/"],
    )
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
            stage_resp = await session.get("/drop.bin")
            assert stage_resp.status == 200
            assert await stage_resp.read() == b"root-stage"

            # Core GET /tasks takes precedence over the root staging route.
            task_resp = await session.get("/tasks", headers={"Cookie": "agent-1"})
            assert task_resp.status == 204
            shadow_stage = await staging_stack.staging_service.get(
                stage_id=shadow_stage.stage_id
            )
            assert shadow_stage.download_count == 0

            reg_resp = await session.post("/register", json={"agent_type": "eula"})
            assert reg_resp.status == 200
    finally:
        await listener.on_stopped()


async def test_staging_streams_directory_asset_as_zip_archive(
    staging_stack, connected_agents_service
):
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w") as archive:
        archive.writestr("run.sh", b"#!/bin/sh\necho hi\n")
        archive.writestr("nested/data.txt", b"hello")
    asset = await staging_stack.assets_service.create_directory(
        content=zip_buf.getvalue(),
        archive_file_format="zip",
        name="bundle",
    )
    await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="bundle",
    )

    listener, port = await _start_http_listener(
        staging_service=staging_stack.staging_service,
        connected_agents_service=connected_agents_service,
        enable_staging=True,
        staging_url_path_prefixes=["/stage"],
    )
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
            response = await session.get("/stage/bundle")
            body = await response.read()
            assert response.status == 200
            assert response.headers["Content-Type"] == "application/zip"
            assert response.headers["Content-Length"] == str(len(body))
    finally:
        await listener.on_stopped()

    with zipfile.ZipFile(io.BytesIO(body), mode="r") as archive:
        assert archive.read("run.sh") == b"#!/bin/sh\necho hi\n"
        assert archive.read("nested/data.txt") == b"hello"


async def test_staging_rejections_all_return_empty_401(
    staging_stack, connected_agents_service
):
    asset = await staging_stack.assets_service.create_file(
        content=b"once",
        name="once.bin",
    )
    other_listener_id = uuid.uuid4()
    staging_stack.known_listener_ids.add(other_listener_id)

    disabled_stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="disabled",
        enabled=False,
    )
    burn_stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="burn",
        max_downloads=1,
    )
    scoped_stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="scoped",
        allowed_listener_ids={other_listener_id},
    )
    missing_asset = await staging_stack.assets_service.create_file(
        content=b"gone",
        name="gone.bin",
    )
    missing_stage = await staging_stack.staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=missing_asset.resource_id,
        key="missing",
    )
    await staging_stack.assets_service.delete(
        resource_id=missing_asset.resource_id,
    )

    listener, port = await _start_http_listener(
        staging_service=staging_stack.staging_service,
        connected_agents_service=connected_agents_service,
        enable_staging=True,
        staging_url_path_prefixes=["/stage"],
    )
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as session:
            first = await session.get(f"/stage/{burn_stage.key}")
            assert (first.status, await first.read()) == (200, b"once")

            for key in (
                "does-not-exist",
                disabled_stage.key,
                burn_stage.key,
                scoped_stage.key,
                missing_stage.key,
            ):
                resp = await session.get(f"/stage/{key}")
                assert (resp.status, await resp.read()) == (401, b"")
    finally:
        await listener.on_stopped()
