import asyncio
import io
import os
import pathlib
import shutil
import threading
import uuid
import zipfile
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
)
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.models.repository_models import RepositoryName
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.objects.stage_objects import pack_directory_to_spool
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


@pytest.fixture
def staging_service(
    events_service: RecordingEventsService,
    payloads_service: PayloadsService,
    assets_service: AssetsService,
    listeners_service: ListenersService,
) -> StagingService:
    return StagingService(
        events_service=events_service,
        payloads_service=payloads_service,
        assets_service=assets_service,
        listeners_service=listeners_service,
    )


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

    payload_stage = staging_service.create(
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
    asset_stage = staging_service.create(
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
        staging_service.get(stage_id=str(payload_stage.stage_id).upper())
        is payload_stage
    )
    assert staging_service.get_by_key(key="updates/app.bin") is payload_stage
    assert staging_service.get_by_key(key="/updates/app.bin") is payload_stage
    assert staging_service.get_all() == [payload_stage, asset_stage]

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
        staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=uuid.uuid4(),
        )
    with pytest.raises(ResourceNotFoundError):
        staging_service.create(
            source_type=StageSourceType.ASSET,
            resource_id=uuid.uuid4(),
        )
    with pytest.raises(ListenerNotFoundError):
        staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            allowed_listener_ids=[uuid.uuid4()],
        )
    with pytest.raises(InvalidStageAllowedListenersError):
        staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            allowed_listener_ids=[],
        )

    for bad_max in (0, -5, True, False):
        with pytest.raises(InvalidStageMaxDownloadsError):
            staging_service.create(
                source_type=StageSourceType.PAYLOAD,
                resource_id=payload.resource_id,
                max_downloads=bad_max,
            )

    assert staging_service.get_all() == []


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
        staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            key=bad_key,
        )

    assert staging_service.get_all() == []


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
    first = staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="shared/key",
    )

    with pytest.raises(DuplicateStageKeyError):
        staging_service.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            key="/shared/key",
        )

    # Clearing the key releases it for another stage.
    staging_service.update(stage_id=first.stage_id, key=None)
    assert first.key is None
    with pytest.raises(StageNotFoundError):
        staging_service.get_by_key(key="shared/key")

    second = staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="shared/key",
    )
    staging_service.delete(stage_id=second.stage_id)

    third = staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="shared/key",
    )
    assert staging_service.get_by_key(key="shared/key") is third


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
    other = staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        key="taken",
    )
    stage = staging_service.create(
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
        staging_service.update(
            stage_id=stage.stage_id,
            name="Should Not Apply",
            key=other.key,
            allowed_listener_ids=[listener_b.listener_id],
        )
    await flush_background_tasks()
    assert stage.name == "Original"
    assert stage.key == "initial"
    assert stage.allowed_listener_ids == frozenset({listener_a.listener_id})
    assert events_service.events_of_type(EventType.STAGE_UPDATED) == []

    # Omitting nullable fields leaves them untouched.
    staging_service.update(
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
    staging_service.update(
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
    staging_service.update(stage_id=stage.stage_id, name="Renamed")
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
    stage = staging_service.create(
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

    stage = staging_service.create(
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
    stage = staging_service.create(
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
    assert stage.status is StageStatus.EXHAUSTED
    assert stage.download_count == 1
    assert staging_service.get(stage_id=stage.stage_id) is stage

    # Resetting download_count returns it to ACTIVE.
    staging_service.update(
        stage_id=stage.stage_id,
        reset_download_count=True,
    )
    assert stage.status is StageStatus.ACTIVE
    assert stage.download_count == 0
    async with await staging_service.consume(identifier=stage.stage_id) as d:
        assert d.size > 0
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
    stage = staging_service.create(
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
    assert stage.download_count == 0

    staging_service.update(stage_id=stage.stage_id, enabled=True)

    # Listener scoping: absent or disallowed listener fails without consuming a slot.
    with pytest.raises(StageListenerNotAllowedError):
        await staging_service.consume(identifier=stage.stage_id)
    with pytest.raises(StageListenerNotAllowedError):
        await staging_service.consume(
            identifier=stage.stage_id,
            listener_id=other_listener.listener_id,
        )
    assert stage.download_count == 0

    # Allowed listener succeeds and emits STAGE_SERVED with its listener_id.
    events_service.clear()
    async with await staging_service.consume(
        identifier=stage.stage_id,
        listener_id=allowed_listener.listener_id,
    ) as delivery:
        assert await delivery.read() == b"secret-stage"
    await flush_background_tasks()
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
    assert stage.download_count == 1

    # Deleting the backing payload record also reports StageResourceMissingError.
    await payloads_service.delete(resource_id=payload.resource_id)
    with pytest.raises(StageResourceMissingError):
        await staging_service.consume(
            identifier=stage.stage_id,
            listener_id=allowed_listener.listener_id,
        )
    assert stage.download_count == 1

    # Directory deleted out from under a stage also leaves download_count untouched.
    dir_payload = await payloads_service.create_directory(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content=_make_zip_bytes(entries={"a.txt": b"1"}),
        name="dir-stage",
    )
    dir_stage = staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=dir_payload.resource_id,
    )
    shutil.rmtree(dir_payload.path)
    with pytest.raises(StageResourceMissingError):
        await staging_service.consume(identifier=dir_stage.stage_id)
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
    payload_stage = staging_service.create(
        source_type=StageSourceType.PAYLOAD, resource_id=payload.resource_id
    )
    asset_stage = staging_service.create(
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
    stage = staging_service.create(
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
    stage = staging_service.create(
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
    assert stage.download_count == 1

    staging_service.update(
        stage_id=stage.stage_id,
        reset_download_count=True,
    )
    assert stage.download_count == 0
    release.set()

    with pytest.raises(RepositoryResourceFileSystemError):
        await failing

    # Rollback from before the reset must not drive download_count below zero.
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
    staging_service.update(
        stage_id=stage.stage_id,
        reset_download_count=True,
    )
    release.set()

    async with await succeeding as delivery:
        assert delivery.size > 0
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
    stage_disabled = staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    events_service.clear()
    consume_disabled = asyncio.create_task(
        staging_service.consume(identifier=stage_disabled.stage_id)
    )
    await asyncio.to_thread(entered.wait, 5)
    staging_service.update(
        stage_id=stage_disabled.stage_id,
        enabled=False,
    )
    release.set()

    with pytest.raises(StageDisabledError):
        await consume_disabled
    await flush_background_tasks()
    assert stage_disabled.download_count == 0
    assert events_service.events_of_type(EventType.STAGE_SERVED) == []

    # Case 2: deleted mid-pack -> StageNotFoundError, no STAGE_SERVED after STAGE_DELETED.
    entered.clear()
    release.clear()
    stage_deleted = staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    events_service.clear()
    consume_deleted = asyncio.create_task(
        staging_service.consume(identifier=stage_deleted.stage_id)
    )
    await asyncio.to_thread(entered.wait, 5)
    staging_service.delete(stage_id=stage_deleted.stage_id)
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
        staging_service.create(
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
            staging_service.create(
                source_type=StageSourceType.ASSET,
                resource_id=asset.resource_id,
                **bad_kwargs,
            )
    assert staging_service.get_all() == []

    stage = staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        max_downloads=1,
    )
    with pytest.raises(InvalidStageDataError):
        await staging_service.consume(
            identifier=stage.stage_id,
            metadata={"bad": "surrogate-\ud800"},
        )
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
    stage = staging_service.create(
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
    stage = staging_service.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        stage_data=caller_stage_data,
    )
    caller_stage_data["nested"].append("mutated")
    assert stage.stage_data == {"nested": ["initial"]}

    updated_stage_data = {"nested": ["updated"]}
    staging_service.update(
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
    first = staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=payload.resource_id,
        name="zulu",
        description="first stage",
        key="updates/one",
    )
    second = staging_service.create(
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
        assert staging_service.get_all(**filters) == expected, filters
