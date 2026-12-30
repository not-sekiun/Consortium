import asyncio
import io
import os
import pathlib
import shutil
import threading
import uuid
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import EventType, StageSourceType, StageStatus
from consortium.api.models.stage_models import StageModel
from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.listeners import BaseListener, BaseListenerTemplate
from consortium.framework.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.framework.service_exceptions.listeners_service_exceptions import (
    ListenerNotFoundError,
)
from consortium.framework.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.framework.service_exceptions.staging_service_exceptions import (
    DuplicateStageKeyError,
    InvalidStageAllowedListenersError,
    InvalidStageDataError,
    InvalidStageKeyError,
    InvalidStageMaxDownloadsError,
    StageDisabledError,
    StageExhaustedError,
    StageListenerNotAllowedError,
    StageNotFoundError,
    StageResourceMissingError,
    StagingDatabaseError,
)
from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
)
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.objects.stage_objects import Stage, pack_directory_to_spool
from consortium.server.services import staging_service as staging_module
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.services.staging_service import StagingService
from consortium.server.services.user_accounts_service import UserAccountsService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


class _DummyListener(BaseListener):
    async def on_running(self) -> None:
        await self.stop_event.wait()


class _DummyListenerTemplate(BaseListenerTemplate):
    label = "test.staging.listener"
    name = "Test Staging Listener"
    description = "Minimal listener template for staging service tests."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Test"}
    listener = _DummyListener
    listener_type = "test_staging"

    def resolve_listener_endpoint(self, parameters) -> str:
        return "test://127.0.0.1:0"


def _make_agent_template() -> MagicMock:
    agent_template = MagicMock(spec=BaseAgentTemplate)
    agent_template.label = "test.staging.agent"
    agent_template.name = "Test Staging Agent"
    agent_template.agent_type = "test_stage_type"
    agent_template.create_agent_generator.side_effect = lambda parameters: (
        SimpleNamespace(parameters=dict(parameters or {}))
    )
    return agent_template


def _make_zip_bytes(entries: dict[str, bytes | None]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            if content is None:
                archive.mkdir(name)
            else:
                archive.writestr(name, content)
    return buffer.getvalue()


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def payloads_service(
    tmp_path: pathlib.Path,
    repository_database: RepositoryDatabase,
    events_service: RecordingEventsService,
) -> PayloadsService:
    payloads_dir = tmp_path / "payloads"
    payloads_dir.mkdir()
    repo_service = RepositoryService(
        repository_directory_path=payloads_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.PAYLOADS,
    )
    agent_templates_service = MagicMock(spec=AgentTemplatesService)
    template = _make_agent_template()
    agent_templates_service.get.return_value = template
    agent_templates_service.get_by_label.return_value = template
    return PayloadsService(
        events_service=events_service,
        repository_service=repo_service,
        agent_templates_service=agent_templates_service,
    )


@pytest.fixture
def assets_service(
    tmp_path: pathlib.Path,
    repository_database: RepositoryDatabase,
    events_service: RecordingEventsService,
) -> AssetsService:
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    repo_service = RepositoryService(
        repository_directory_path=assets_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    user_accounts_service = MagicMock(spec=UserAccountsService)
    return AssetsService(
        events_service=events_service,
        repository_service=repo_service,
        user_accounts_service=user_accounts_service,
    )


@pytest.fixture
def listeners_service(events_service: RecordingEventsService) -> ListenersService:
    listener_template = _DummyListenerTemplate()
    listener_template._services = make_extension_services()
    listener_templates_service = MagicMock()
    listener_templates_service.get.return_value = listener_template
    return ListenersService(
        listener_templates_service=listener_templates_service,
        events_service=events_service,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )


# In a file, so that a second service can open it and several connections write to it
# at the same time.
@pytest.fixture
def database_url(tmp_path: pathlib.Path) -> str:
    return f"sqlite+aiosqlite:///{(tmp_path / 'stages.db').as_posix()}"


@pytest.fixture
async def stages_database(database_url: str) -> AsyncIterator[StagesDatabase]:
    engine = await initialize_database(connection_string=database_url)
    try:
        yield StagesDatabase(session_factory=create_session_factory(engine=engine))
    finally:
        await engine.dispose()


@pytest.fixture
def staging_service(
    events_service: RecordingEventsService,
    payloads_service: PayloadsService,
    assets_service: AssetsService,
    listeners_service: ListenersService,
    stages_database: StagesDatabase,
) -> StagingService:
    return StagingService(
        events_service=events_service,
        payloads_service=payloads_service,
        assets_service=assets_service,
        listeners_service=listeners_service,
        stages_database=stages_database,
    )


def _ids(stages: list[Stage]) -> list[uuid.UUID]:
    return [stage.stage_id for stage in stages]


async def test_create_lookup_and_list_stages_for_payload_and_asset(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    assets_service: AssetsService,
    listeners_service: ListenersService,
    events_service: RecordingEventsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"stage-1-payload",
        name="agent.bin",
    )
    asset = await assets_service.create_file(
        content=b"shellcode-blob",
        name="loader.bin",
    )
    listener = listeners_service.create(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    events_service.clear()

    payload_stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="/updates/app.bin",
        name="Payload Stage",
        description="Hosts stage 1.",
        allowed_listener_ids=[listener.listener_id],
        max_downloads=2,
        enabled=True,
        stage_data={"platform": "windows"},
    )
    asset_stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
    )
    await flush_background_tasks()

    assert payload_stage.key == "updates/app.bin"
    assert payload_stage.status is StageStatus.ACTIVE
    assert payload_stage.allowed_listener_ids == frozenset({listener.listener_id})
    assert payload_stage.download_count == 0
    assert payload_stage.datetime_last_served is None
    StageModel.model_validate(payload_stage.to_json())

    assert asset_stage.key is None
    assert asset_stage.name
    assert asset_stage.allowed_listener_ids is None
    assert asset_stage.max_downloads is None
    StageModel.model_validate(asset_stage.to_json())

    assert (
        await staging_service.get(stage_id=str(payload_stage.stage_id).upper())
    ).to_json() == payload_stage.to_json()
    for key in ("updates/app.bin", "/updates/app.bin"):
        found = await staging_service.get_by_key(key=key)
        assert found.to_json() == payload_stage.to_json()
    assert _ids(await staging_service.get_all()) == _ids([payload_stage, asset_stage])

    created_events = events_service.events_of_type(EventType.STAGE_CREATED)
    assert len(created_events) == 2
    assert created_events[0].data["stage_id"] == str(payload_stage.stage_id)


async def test_create_stage_validation_errors_leave_state_unchanged(
    staging_service: StagingService,
    payloads_service: PayloadsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"bytes",
        name="agent.bin",
    )

    with pytest.raises(ResourceNotFoundError):
        await staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=uuid.uuid4(),
        )
    with pytest.raises(ResourceNotFoundError):
        await staging_service.create(
            source_type=StageSourceType.ASSET,
            resource_id=uuid.uuid4(),
        )
    with pytest.raises(ListenerNotFoundError):
        await staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            allowed_listener_ids=[uuid.uuid4()],
        )
    with pytest.raises(InvalidStageAllowedListenersError):
        await staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            allowed_listener_ids=[],
        )

    for bad_max in (0, -5, True, False, 2**31):
        with pytest.raises(InvalidStageMaxDownloadsError):
            await staging_service.create(
                source_type=StageSourceType.PAYLOAD,
                resource_id=payload.resource_id,
                max_downloads=bad_max,
            )

    assert await staging_service.get_all() == []


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        "/",
        "///",
        " lead",
        "trail ",
        "has\nnewline",
        "has\x00null",
        "win\\path",
        "../escape",
        "a/../b",
        "a/./b",
        "a//b",
        "trailing/",
        "00000000-0000-4000-8000-000000000001",
        pytest.param("k" * 2049, id="too-long"),
        # 1025 characters of 2 bytes each.
        pytest.param("\u00e9" * 1025, id="too-many-bytes"),
    ],
)
async def test_create_stage_rejects_invalid_keys(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    bad_key: str,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"bytes",
        name="agent.bin",
    )

    with pytest.raises(InvalidStageKeyError):
        await staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            key=bad_key,
        )

    assert await staging_service.get_all() == []


async def test_duplicate_key_rejected_until_cleared_or_deleted(
    staging_service: StagingService,
    payloads_service: PayloadsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"bytes",
        name="agent.bin",
    )
    first = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="shared/key",
    )

    with pytest.raises(DuplicateStageKeyError):
        await staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            key="/shared/key",
        )

    # Clearing the key releases it for another stage.
    first = await staging_service.update(stage_id=first.stage_id, key=None)
    assert first.key is None
    with pytest.raises(StageNotFoundError):
        await staging_service.get_by_key(key="shared/key")

    second = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="shared/key",
    )
    await staging_service.delete(stage_id=second.stage_id)

    third = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="shared/key",
    )
    found = await staging_service.get_by_key(key="shared/key")
    assert found.stage_id == third.stage_id


async def test_update_stage_omitted_vs_none_and_atomic_validation(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    listeners_service: ListenersService,
    events_service: RecordingEventsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"bytes",
        name="agent.bin",
    )
    listener_a = listeners_service.create(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    listener_b = listeners_service.create(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    other = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="taken",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="initial",
        name="Original",
        description="Old desc",
        allowed_listener_ids=[listener_a.listener_id],
        max_downloads=3,
        stage_data={"v": 1},
    )
    events_service.clear()

    # A failing update must not partially apply valid fields alongside the invalid one.
    with pytest.raises(DuplicateStageKeyError):
        await staging_service.update(
            stage_id=stage.stage_id,
            name="Should Not Apply",
            key=other.key,
            allowed_listener_ids=[listener_b.listener_id],
        )
    await flush_background_tasks()
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.name == "Original"
    assert stage.key == "initial"
    assert stage.allowed_listener_ids == frozenset({listener_a.listener_id})
    assert events_service.events_of_type(EventType.STAGE_UPDATED) == []

    # Omitting nullable fields leaves them untouched.
    stage = await staging_service.update(
        stage_id=stage.stage_id,
        name="Renamed",
    )
    await flush_background_tasks()
    assert stage.name == "Renamed"
    assert stage.key == "initial"
    assert stage.allowed_listener_ids == frozenset({listener_a.listener_id})
    assert stage.max_downloads == 3
    assert len(events_service.events_of_type(EventType.STAGE_UPDATED)) == 1

    # Passing None explicitly clears nullable fields.
    stage = await staging_service.update(
        stage_id=stage.stage_id,
        key=None,
        allowed_listener_ids=None,
        max_downloads=None,
        enabled=False,
        stage_data={"v": 2},
    )
    await flush_background_tasks()
    assert stage.key is None
    assert stage.allowed_listener_ids is None
    assert stage.max_downloads is None
    assert stage.enabled is False
    assert stage.status is StageStatus.DISABLED
    assert stage.stage_data == {"v": 2}
    assert len(events_service.events_of_type(EventType.STAGE_UPDATED)) == 2

    # No-op update emits no event.
    await staging_service.update(stage_id=stage.stage_id, name="Renamed")
    await flush_background_tasks()
    assert len(events_service.events_of_type(EventType.STAGE_UPDATED)) == 2


async def test_consume_single_file_stage_streams_and_converts_to_payload(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    events_service: RecordingEventsService,
):
    content = b"A" * (128 * 1024 + 17)
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=content,
        name="../nested/stage1.exe",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="static/update.bin",
    )
    events_service.clear()

    async with await staging_service.consume(
        identifier="/static/update.bin",
        metadata={"remote_ip": "192.0.2.10"},
    ) as delivery:
        assert delivery.stage_id == stage.stage_id
        assert delivery.key == "static/update.bin"
        assert delivery.source_type is StageSourceType.PAYLOAD
        assert delivery.resource_id == payload.resource_id
        assert delivery.size == len(content)
        assert delivery.filename == "stage1.exe"
        assert delivery.content_type == "application/octet-stream"
        assert delivery.is_archive is False

        streamed = bytearray()
        async for chunk in delivery:
            streamed.extend(chunk)
        assert bytes(streamed) == content
        assert await delivery.read() == content

        task_payload = await delivery.to_payload()
        assert task_payload.filename == "stage1.exe"
        assert task_payload.content_type == "application/octet-stream"
        assert await task_payload.read() == content

    # Closed delivery refuses further reads.
    with pytest.raises(ValueError):
        await delivery.read()

    await flush_background_tasks()
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 1
    assert stage.datetime_last_served is not None
    [served] = events_service.events_of_type(EventType.STAGE_SERVED)
    assert served.data["stage"]["download_count"] == 1
    assert served.data["listener_id"] is None
    assert served.data["metadata"] == {"remote_ip": "192.0.2.10"}


async def test_consume_directory_stage_auto_zips_and_skips_symlinks(
    staging_service: StagingService,
    assets_service: AssetsService,
    tmp_path: pathlib.Path,
):
    archive_bytes = _make_zip_bytes(
        entries={
            "runner.py": b"print('hi')",
            "sub/module.bin": b"\x00\x01\x02",
            "empty_dir/": None,
        }
    )
    asset = await assets_service.create_directory(
        content=archive_bytes,
        archive_file_format="zip",
        name="bundle",
    )

    # Plant an out-of-tree symlink inside the repository directory when the OS allows
    # creating symlinks, to verify packing never follows or includes links.
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("do-not-leak", encoding="utf-8")
    symlink_created = False
    try:
        os.symlink(outside_secret, asset.path / "link.txt")
        symlink_created = True
    except OSError:
        pass

    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
    )

    async with await staging_service.consume(identifier=stage.stage_id) as delivery:
        assert delivery.is_archive is True
        assert delivery.filename == "bundle.zip"
        assert delivery.content_type == "application/zip"

        # Two concurrent reads on the same spooled delivery must each see full bytes.
        first_bytes, second_bytes = await asyncio.gather(
            delivery.read(),
            delivery.read(),
        )
        assert first_bytes == second_bytes
        assert len(first_bytes) == delivery.size

        task_payload = await delivery.to_payload()
        assert task_payload.filename == "bundle.zip"
        assert await task_payload.read() == first_bytes

        with zipfile.ZipFile(io.BytesIO(first_bytes), mode="r") as zf:
            names = set(zf.namelist())
            assert "runner.py" in names
            assert "sub/module.bin" in names
            assert "empty_dir/" in names
            assert zf.read("runner.py") == b"print('hi')"
            assert zf.read("sub/module.bin") == b"\x00\x01\x02"
            if symlink_created:
                assert "link.txt" not in names


async def test_consume_burn_after_read_exhaustion_reset_and_concurrency(
    staging_service: StagingService,
    assets_service: AssetsService,
):
    archive_bytes = _make_zip_bytes(entries={"stage.bin": b"x" * 4096})
    asset = await assets_service.create_directory(
        content=archive_bytes,
        archive_file_format="zip",
        name="one-shot",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )

    # Two concurrent consumes against max_downloads=1: exactly one succeeds.
    results = await asyncio.gather(
        staging_service.consume(identifier=stage.stage_id),
        staging_service.consume(identifier=stage.stage_id),
        return_exceptions=True,
    )
    deliveries = [r for r in results if not isinstance(r, BaseException)]
    errors = [r for r in results if isinstance(r, BaseException)]
    assert len(deliveries) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], StageExhaustedError)
    deliveries[0].close()

    # Stage remains visible as EXHAUSTED rather than auto-deleting.
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.status is StageStatus.EXHAUSTED
    assert stage.download_count == 1

    # Resetting download_count returns it to ACTIVE.
    stage = await staging_service.update(
        stage_id=stage.stage_id,
        reset_download_count=True,
    )
    assert stage.status is StageStatus.ACTIVE
    assert stage.download_count == 0
    async with await staging_service.consume(identifier=stage.stage_id) as d:
        assert d.size > 0
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.status is StageStatus.EXHAUSTED


async def test_consume_enforces_disabled_listener_scope_and_missing_resource(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    listeners_service: ListenersService,
    events_service: RecordingEventsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"secret-stage",
        name="stage.bin",
    )
    allowed_listener = listeners_service.create(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    other_listener = listeners_service.create(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        allowed_listener_ids=[allowed_listener.listener_id],
        max_downloads=5,
        enabled=False,
    )

    # Disabled.
    with pytest.raises(StageDisabledError):
        await staging_service.consume(
            identifier=stage.stage_id,
            listener_id=allowed_listener.listener_id,
        )
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0

    await staging_service.update(stage_id=stage.stage_id, enabled=True)

    # Listener scoping: absent or disallowed listener fails without consuming a slot.
    with pytest.raises(StageListenerNotAllowedError):
        await staging_service.consume(identifier=stage.stage_id)
    with pytest.raises(StageListenerNotAllowedError):
        await staging_service.consume(
            identifier=stage.stage_id,
            listener_id=other_listener.listener_id,
        )
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0

    # Allowed listener succeeds and emits STAGE_SERVED with its listener_id.
    events_service.clear()
    async with await staging_service.consume(
        identifier=stage.stage_id,
        listener_id=allowed_listener.listener_id,
    ) as delivery:
        assert await delivery.read() == b"secret-stage"
    await flush_background_tasks()
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 1
    [served] = events_service.events_of_type(EventType.STAGE_SERVED)
    assert served.data["listener_id"] == str(allowed_listener.listener_id)

    # Deleting the backing file from disk rejects delivery without changing download_count.
    os.unlink(payload.path)
    with pytest.raises(StageResourceMissingError):
        await staging_service.consume(
            identifier=stage.stage_id,
            listener_id=allowed_listener.listener_id,
        )
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 1

    # Deleting the backing payload record also reports StageResourceMissingError.
    await payloads_service.delete(resource_id=payload.resource_id)
    with pytest.raises(StageResourceMissingError):
        await staging_service.consume(
            identifier=stage.stage_id,
            listener_id=allowed_listener.listener_id,
        )
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 1

    # Directory deleted out from under a stage also leaves download_count untouched.
    dir_payload = await payloads_service.create_directory(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=_make_zip_bytes(entries={"a.txt": b"1"}),
        name="dir-stage",
    )
    dir_stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=dir_payload.resource_id,
    )
    shutil.rmtree(dir_payload.path)
    with pytest.raises(StageResourceMissingError):
        await staging_service.consume(identifier=dir_stage.stage_id)
    dir_stage = await staging_service.get(stage_id=dir_stage.stage_id)
    assert dir_stage.download_count == 0


async def test_status_reports_a_missing_resource_before_any_other_status(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    assets_service: AssetsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"payload",
        name="payload.bin",
    )
    asset = await assets_service.create_file(content=b"asset", name="asset.bin")
    payload_stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD, resource_id=payload.resource_id
    )
    asset_stage = await staging_service.create(
        source_type=StageSourceType.ASSET, resource_id=asset.resource_id, enabled=False
    )
    assert payload_stage.status is StageStatus.ACTIVE
    assert asset_stage.status is StageStatus.DISABLED

    # Gone from disk, but still recorded.
    os.unlink(payload.path)
    assert payload_stage.status is StageStatus.RESOURCE_MISSING

    # Deleted, but with something left on disk, as when a directory cannot be removed
    # completely.
    await assets_service.delete(resource_id=asset.resource_id)
    asset.path.write_bytes(b"left over")
    assert asset_stage.status is StageStatus.RESOURCE_MISSING
    assert (
        StageModel.model_validate(asset_stage.to_json()).status
        is StageStatus.RESOURCE_MISSING
    )


async def test_consume_rolls_back_download_count_when_delivery_build_fails(
    staging_service: StagingService,
    assets_service: AssetsService,
    monkeypatch: pytest.MonkeyPatch,
):
    asset = await assets_service.create_directory(
        content=_make_zip_bytes(entries={"stage.bin": b"payload"}),
        archive_file_format="zip",
        name="failing-pack",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )

    # No public path deterministically injects an I/O fault strictly between the
    # `exists_on_disk` pre-check and directory packing, so patch the packing helper to
    # verify the reserved download slot rolls back cleanly.
    def _fail_pack(_directory_path):
        raise RepositoryResourceFileSystemError(
            operation="archive the staged directory",
            path=str(_directory_path),
            underlying_error="OSError: simulated disk read error",
        )

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _fail_pack)

    with pytest.raises(RepositoryResourceFileSystemError):
        await staging_service.consume(identifier=stage.stage_id)

    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0
    assert stage.status is StageStatus.ACTIVE


async def test_reset_download_count_during_inflight_pack_preserves_limit(
    staging_service: StagingService,
    assets_service: AssetsService,
    monkeypatch: pytest.MonkeyPatch,
):
    asset = await assets_service.create_directory(
        content=_make_zip_bytes(entries={"stage.bin": b"payload"}),
        archive_file_format="zip",
        name="reset-race",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )

    # Deterministic synchronization seam to force reset_download_count mid-pack.
    entered = threading.Event()
    release = threading.Event()

    def _blocking_fail_pack(directory_path):
        entered.set()
        release.wait(timeout=5)
        raise RepositoryResourceFileSystemError(
            operation="archive the staged directory",
            path=str(directory_path),
            underlying_error="OSError: boom",
        )

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _blocking_fail_pack)

    failing = asyncio.create_task(staging_service.consume(identifier=stage.stage_id))
    await asyncio.to_thread(entered.wait, 5)
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 1

    await staging_service.update(
        stage_id=stage.stage_id,
        reset_download_count=True,
    )
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0
    release.set()

    with pytest.raises(RepositoryResourceFileSystemError):
        await failing

    # Rollback from before the reset must not drive download_count below zero.
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0
    assert stage.status is StageStatus.ACTIVE

    # Now test pack succeeding after reset: the delivery counts toward the post-reset limit.
    entered.clear()
    release.clear()

    def _blocking_ok_pack(directory_path):
        entered.set()
        release.wait(timeout=5)
        return pack_directory_to_spool(directory_path=directory_path)

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _blocking_ok_pack)

    succeeding = asyncio.create_task(staging_service.consume(identifier=stage.stage_id))
    await asyncio.to_thread(entered.wait, 5)
    await staging_service.update(
        stage_id=stage.stage_id,
        reset_download_count=True,
    )
    release.set()

    async with await succeeding as delivery:
        assert delivery.size > 0
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 1
    assert stage.status is StageStatus.EXHAUSTED


async def test_delete_or_disable_during_inflight_pack_aborts_delivery(
    staging_service: StagingService,
    assets_service: AssetsService,
    events_service: RecordingEventsService,
    monkeypatch: pytest.MonkeyPatch,
):
    asset = await assets_service.create_directory(
        content=_make_zip_bytes(entries={"stage.bin": b"payload"}),
        archive_file_format="zip",
        name="mid-pack-state",
    )

    entered = threading.Event()
    release = threading.Event()

    # Deterministic seam to mutate stage state while directory packing is in flight.
    def _blocking_pack(directory_path):
        entered.set()
        release.wait(timeout=5)
        return pack_directory_to_spool(directory_path=directory_path)

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _blocking_pack)

    # Case 1: disabled mid-pack -> StageDisabledError, slot rolled back, no STAGE_SERVED.
    stage_disabled = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    events_service.clear()
    consume_disabled = asyncio.create_task(
        staging_service.consume(identifier=stage_disabled.stage_id)
    )
    await asyncio.to_thread(entered.wait, 5)
    await staging_service.update(
        stage_id=stage_disabled.stage_id,
        enabled=False,
    )
    release.set()

    with pytest.raises(StageDisabledError):
        await consume_disabled
    await flush_background_tasks()
    stage_disabled = await staging_service.get(stage_id=stage_disabled.stage_id)
    assert stage_disabled.download_count == 0
    assert events_service.events_of_type(EventType.STAGE_SERVED) == []

    # Case 2: deleted mid-pack -> StageNotFoundError, no STAGE_SERVED after STAGE_DELETED.
    entered.clear()
    release.clear()
    stage_deleted = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    events_service.clear()
    consume_deleted = asyncio.create_task(
        staging_service.consume(identifier=stage_deleted.stage_id)
    )
    await asyncio.to_thread(entered.wait, 5)
    await staging_service.delete(stage_id=stage_deleted.stage_id)
    release.set()

    with pytest.raises(StageNotFoundError):
        await consume_deleted
    await flush_background_tasks()
    assert events_service.events_of_type(EventType.STAGE_SERVED) == []


async def test_unencodable_fields_and_metadata_rejected_without_side_effects(
    staging_service: StagingService,
    assets_service: AssetsService,
):
    asset = await assets_service.create_file(content=b"bytes", name="enc.bin")

    with pytest.raises(InvalidStageKeyError):
        await staging_service.create(
            source_type=StageSourceType.ASSET,
            resource_id=asset.resource_id,
            key="bad-\ud800",
        )
    for bad_kwargs in (
        {"name": "bad-\ud800"},
        {"description": "bad-\ud800"},
        {"stage_data": {"k": "bad-\ud800"}},
    ):
        with pytest.raises(InvalidStageDataError):
            await staging_service.create(
                source_type=StageSourceType.ASSET,
                resource_id=asset.resource_id,
                **bad_kwargs,
            )
    assert await staging_service.get_all() == []

    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    with pytest.raises(InvalidStageDataError):
        await staging_service.consume(
            identifier=stage.stage_id,
            metadata={"bad": "surrogate-\ud800"},
        )
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.download_count == 0


async def test_stage_delivery_close_does_not_block_while_read_is_active(
    staging_service: StagingService,
    assets_service: AssetsService,
):
    asset = await assets_service.create_directory(
        content=_make_zip_bytes(entries={"stage.bin": b"x" * 1024}),
        archive_file_format="zip",
        name="close-test",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
    )
    delivery = await staging_service.consume(identifier=stage.stage_id)

    # Hold the internal I/O lock to simulate a slow worker-thread read, confirming
    # close() returns immediately without contending on I/O.
    delivery._io_lock.acquire()
    try:
        read_task = asyncio.create_task(delivery.read())
        await asyncio.sleep(0.02)
        delivery.close()
        assert delivery._closed is True
    finally:
        delivery._io_lock.release()

    data = await read_task
    assert len(data) == delivery.size
    with pytest.raises(ValueError):
        await delivery.read()


async def test_stage_data_and_consume_metadata_are_copied_for_isolation(
    staging_service: StagingService,
    assets_service: AssetsService,
    events_service: RecordingEventsService,
):
    asset = await assets_service.create_file(
        content=b"bytes",
        name="iso.bin",
    )
    caller_stage_data = {"nested": ["initial"]}
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        stage_data=caller_stage_data,
    )
    caller_stage_data["nested"].append("mutated")
    assert stage.stage_data == {"nested": ["initial"]}
    stage = await staging_service.get(stage_id=stage.stage_id)
    assert stage.stage_data == {"nested": ["initial"]}

    updated_stage_data = {"nested": ["updated"]}
    stage = await staging_service.update(
        stage_id=stage.stage_id,
        stage_data=updated_stage_data,
    )
    updated_stage_data["nested"].append("mutated")
    assert stage.stage_data == {"nested": ["updated"]}

    events_service.clear()
    caller_metadata = {"tags": ["a"]}
    async with await staging_service.consume(
        identifier=stage.stage_id,
        metadata=caller_metadata,
    ):
        pass
    caller_metadata["tags"].append("mutated")
    await flush_background_tasks()
    [served] = events_service.events_of_type(EventType.STAGE_SERVED)
    assert served.data["metadata"] == {"tags": ["a"]}


async def test_stage_list_filters_searches_and_sorts_by_its_fields(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    assets_service: AssetsService,
):
    payload = await payloads_service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=b"bytes",
        name="agent.bin",
    )
    asset = await assets_service.create_file(content=b"bytes", name="tool.bin")
    first = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        name="zulu",
        description="first stage",
        key="updates/one",
    )
    second = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        name="alpha",
        description="second stage",
        enabled=False,
    )

    for filters, expected in (
        ({}, [first, second]),
        ({"resource_id": str(asset.resource_id).upper()}, [second]),
        ({"resource_id": "not-a-uuid"}, []),
        ({"enabled": True}, [first]),
        ({"enabled": False}, [second]),
        ({"search": "ZUL"}, [first]),
        ({"search": "second"}, [second]),
        ({"search": "updates/"}, [first]),
        ({"sort": "-datetime_created"}, [second, first]),
        ({"sort": "name"}, [second, first]),
        ({"ids": [second.stage_id]}, [second]),
        ({"id_prefix": str(first.stage_id)}, [first]),
        ({"limit": 1, "offset": 1}, [second]),
    ):
        stages = await staging_service.get_all(**filters)
        assert _ids(stages) == _ids(expected), filters


async def test_stages_their_counts_and_keys_survive_a_restart(
    staging_service: StagingService,
    payloads_service: PayloadsService,
    assets_service: AssetsService,
    listeners_service: ListenersService,
    events_service: RecordingEventsService,
    database_url: str,
):
    asset = await assets_service.create_file(content=b"kept", name="kept.bin")
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="kept",
        max_downloads=2,
    )
    async with await staging_service.consume(identifier="kept"):
        pass
    stored = await staging_service.get(stage_id=stage.stage_id)

    engine = await initialize_database(connection_string=database_url)
    try:
        restarted = StagingService(
            events_service=events_service,
            payloads_service=payloads_service,
            assets_service=assets_service,
            listeners_service=listeners_service,
            stages_database=StagesDatabase(
                session_factory=create_session_factory(engine=engine)
            ),
        )
        found = await restarted.get_by_key(key="kept")
        assert found.to_json() == stored.to_json()
        assert found.download_count == 1

        async with await restarted.consume(identifier="kept") as delivery:
            assert await delivery.read() == b"kept"
        with pytest.raises(StageExhaustedError):
            await restarted.consume(identifier="kept")
    finally:
        await engine.dispose()


async def test_concurrent_consumes_never_pass_max_downloads(
    staging_service: StagingService,
    assets_service: AssetsService,
):
    asset = await assets_service.create_file(content=b"bytes", name="few.bin")
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=3,
    )

    results = await asyncio.gather(
        *(staging_service.consume(identifier=stage.stage_id) for _ in range(20)),
        return_exceptions=True,
    )

    refused = [r for r in results if isinstance(r, StageExhaustedError)]
    deliveries = [r for r in results if not isinstance(r, BaseException)]
    for delivery in deliveries:
        delivery.close()
    assert (len(deliveries), len(refused)) == (3, 17)
    assert (await staging_service.get(stage_id=stage.stage_id)).download_count == 3


async def test_concurrent_creates_with_one_key_make_one_stage(
    staging_service: StagingService,
    assets_service: AssetsService,
):
    asset = await assets_service.create_file(content=b"bytes", name="one.bin")

    results = await asyncio.gather(
        *(
            staging_service.create(
                source_type=StageSourceType.ASSET,
                resource_id=asset.resource_id,
                key="only-one",
            )
            for _ in range(10)
        ),
        return_exceptions=True,
    )

    created = [r for r in results if isinstance(r, Stage)]
    refused = [r for r in results if isinstance(r, DuplicateStageKeyError)]
    assert (len(created), len(refused)) == (1, 9)
    assert _ids(await staging_service.get_all()) == _ids(created)


async def test_stage_data_is_stored_as_plain_json(
    staging_service: StagingService,
    assets_service: AssetsService,
):
    asset = await assets_service.create_file(content=b"bytes", name="data.bin")
    identifier = uuid.uuid4()

    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        stage_data={
            "when": datetime(2026, 1, 2, tzinfo=UTC),
            "id": identifier,
            "ratio": float("nan"),
        },
    )

    expected = {
        "when": "2026-01-02T00:00:00Z",
        "id": str(identifier),
        "ratio": None,
    }
    assert stage.stage_data == expected
    assert (await staging_service.get(stage_id=stage.stage_id)).stage_data == expected


async def test_cancelling_a_consume_while_it_packs_gives_the_download_back(
    staging_service: StagingService,
    assets_service: AssetsService,
    monkeypatch: pytest.MonkeyPatch,
):
    asset = await assets_service.create_directory(
        content=_make_zip_bytes(entries={"stage.bin": b"payload"}),
        archive_file_format="zip",
        name="cancelled",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    entered = threading.Event()
    release = threading.Event()

    # Deterministic seam: hold the packing thread until the caller is cancelled.
    def _blocking_pack(directory_path):
        entered.set()
        release.wait(timeout=5)
        return pack_directory_to_spool(directory_path=directory_path)

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _blocking_pack)

    consuming = asyncio.create_task(staging_service.consume(identifier=stage.stage_id))
    await asyncio.to_thread(entered.wait, 5)
    consuming.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await consuming
    finally:
        release.set()

    assert (await staging_service.get(stage_id=stage.stage_id)).download_count == 0


@pytest.mark.parametrize("method", ["reserve_download", "confirm_download"])
async def test_cancelling_a_consume_during_a_write_gives_the_download_back(
    staging_service: StagingService,
    stages_database: StagesDatabase,
    assets_service: AssetsService,
    events_service: RecordingEventsService,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
):
    asset = await assets_service.create_file(content=b"bytes", name="write.bin")
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    written = asyncio.Event()
    release = asyncio.Event()
    real_write = getattr(stages_database, method)

    # No public path can cancel between the commit and the answer to it.
    async def _slow_answer(**kwargs):
        result = await real_write(**kwargs)
        written.set()
        await release.wait()
        return result

    monkeypatch.setattr(stages_database, method, _slow_answer)

    consuming = asyncio.create_task(staging_service.consume(identifier=stage.stage_id))
    await written.wait()
    consuming.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await consuming
    await flush_background_tasks()

    assert (await staging_service.get(stage_id=stage.stage_id)).download_count == 0
    assert events_service.events_of_type(EventType.STAGE_SERVED) == []


async def _raise_database_error(**_kwargs):
    raise BaseDatabaseError(message="injected database failure")


@pytest.mark.parametrize(
    ("method", "call"),
    [
        (
            "create",
            lambda service, stage: service.create(
                source_type=stage.source_type, resource_id=stage.resource_id
            ),
        ),
        ("find", lambda service, stage: service.get(stage_id=stage.stage_id)),
        ("find_by_key", lambda service, stage: service.get_by_key(key="broken")),
        ("get_all", lambda service, stage: service.get_all()),
        (
            "update",
            lambda service, stage: service.update(
                stage_id=stage.stage_id, name="Renamed"
            ),
        ),
        ("delete", lambda service, stage: service.delete(stage_id=stage.stage_id)),
        (
            "reserve_download",
            lambda service, stage: service.consume(identifier=stage.stage_id),
        ),
        (
            "confirm_download",
            lambda service, stage: service.consume(identifier=stage.stage_id),
        ),
    ],
)
async def test_database_failures_become_staging_database_errors(
    staging_service: StagingService,
    stages_database: StagesDatabase,
    assets_service: AssetsService,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    call,
):
    asset = await assets_service.create_file(content=b"bytes", name="broken.bin")
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )

    with monkeypatch.context() as patched:
        patched.setattr(stages_database, method, _raise_database_error)
        with pytest.raises(StagingDatabaseError) as exc_info:
            await call(staging_service, stage)

    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)
    # A failed confirm gives its download back.
    assert (await staging_service.get(stage_id=stage.stage_id)).download_count == 0


async def test_a_failed_release_leaves_the_download_counted_and_the_first_error(
    staging_service: StagingService,
    stages_database: StagesDatabase,
    assets_service: AssetsService,
    monkeypatch: pytest.MonkeyPatch,
):
    asset = await assets_service.create_directory(
        content=_make_zip_bytes(entries={"stage.bin": b"payload"}),
        archive_file_format="zip",
        name="unreleased",
    )
    stage = await staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
    )

    def _fail_pack(directory_path):
        raise RepositoryResourceFileSystemError(
            operation="archive the staged directory",
            path=str(directory_path),
            underlying_error="OSError: boom",
        )

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _fail_pack)
    monkeypatch.setattr(stages_database, "release_download", _raise_database_error)

    with pytest.raises(RepositoryResourceFileSystemError):
        await staging_service.consume(identifier=stage.stage_id)

    assert (await staging_service.get(stage_id=stage.stage_id)).download_count == 1
