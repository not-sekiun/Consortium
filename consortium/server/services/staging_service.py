import asyncio
import copy
import uuid
from collections.abc import Collection, Coroutine, Iterable
from typing import Any

from loguru import logger
from pydantic import JsonValue
from pydantic_core import PydanticSerializationError, from_json, to_json

from consortium.api.models.enums import EventType, StageSourceType
from consortium.api.models.stage_models import StageSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.utils import (
    generate_random_human_readable_name,
    utc_now,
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
    StagingServiceError,
)
from consortium.framework.services.staging_service import StagingServiceProtocol
from consortium.server.database.stages_database import MISSING, StagesDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.objects.asset_objects import Asset
from consortium.server.objects.payload_objects import Payload
from consortium.server.objects.stage_objects import (
    Stage,
    StageDelivery,
    StageRecord,
    StageRefusal,
    pack_directory_to_spool,
    sanitize_stage_filename,
    stat_stage_file_size,
)
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.events_service import EventsService
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import check_page
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import (
    canonicalize_uuid,
    parse_uuid,
    parse_uuids,
)

_RESOURCE_MISSING_ERRORS = (FileNotFoundError, NotADirectoryError)
# The column is a 32-bit integer on PostgreSQL.
_LARGEST_MAX_DOWNLOADS = 2_147_483_647
# PostgreSQL refuses index entries above about 2700 bytes, and keys are unique.
_LARGEST_KEY_BYTES = 2048


def _require_json_encodable(value: Any, field_name: str) -> None:
    try:
        to_json(value, inf_nan_mode="null")
    except PydanticSerializationError, TypeError, ValueError:
        raise InvalidStageDataError(field_name=field_name) from None


# The database serializes with `json.dumps`, which refuses some of what is accepted
# here, such as a datetime or a UUID. Converting through the encoder that checks the
# value stores whatever it accepts.
def _to_plain_json(value: Any, field_name: str) -> Any:
    try:
        return from_json(to_json(value, inf_nan_mode="null"))
    except PydanticSerializationError, TypeError, ValueError:
        raise InvalidStageDataError(field_name=field_name) from None


def _normalize_and_validate_key(key: str) -> str:
    try:
        key.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidStageKeyError(
            key=repr(key),
            reason="Key must be valid UTF-8.",
        ) from None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise InvalidStageKeyError(
            key=key,
            reason="Key must not contain control characters.",
        )
    if key != key.strip():
        raise InvalidStageKeyError(
            key=key,
            reason="Key must not have leading or trailing whitespace.",
        )
    normalized = key.lstrip("/")
    if not normalized:
        raise InvalidStageKeyError(
            key=key,
            reason="Key must not be empty.",
        )
    if len(normalized.encode("utf-8")) > _LARGEST_KEY_BYTES:
        raise InvalidStageKeyError(
            key=key,
            reason=f"Key must not be longer than {_LARGEST_KEY_BYTES} UTF-8 bytes.",
        )
    if "\\" in normalized:
        raise InvalidStageKeyError(
            key=key,
            reason="Key must not contain backslashes.",
        )
    segments = normalized.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise InvalidStageKeyError(
            key=key,
            reason="Key must not contain empty or path-traversal segments.",
        )
    if canonicalize_uuid(value=normalized) is not None:
        raise InvalidStageKeyError(
            key=key,
            reason="Key must not be formatted as a UUID.",
        )
    return normalized


def _validate_max_downloads(max_downloads: int) -> int:
    if (
        isinstance(max_downloads, bool)
        or not isinstance(max_downloads, int)
        or max_downloads <= 0
        or max_downloads > _LARGEST_MAX_DOWNLOADS
    ):
        raise InvalidStageMaxDownloadsError(max_downloads=max_downloads)
    return max_downloads


# Awaits `coro` to the end even if the current task is cancelled, so that it is known
# whether what it writes was written. Returns its result and the last cancellation that
# arrived, or None.
async def _await_uninterruptible[T](
    coro: Coroutine[Any, Any, T],
) -> tuple[T, asyncio.CancelledError | None]:
    task = asyncio.create_task(coro)
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError as exc:
            if task.cancelled():
                raise
            cancelled = exc


async def _convert_database_errors[T](
    operation: str, coro: Coroutine[Any, Any, T]
) -> T:
    try:
        return await coro
    except BaseDatabaseError as exc:
        raise StagingDatabaseError(
            operation=operation, underlying_error=exc.message
        ) from exc


def _refusal_error(
    refusal: StageRefusal,
    record: StageRecord,
    listener_id: str | uuid.UUID | None,
) -> StagingServiceError:
    match refusal:
        case StageRefusal.DISABLED:
            return StageDisabledError(stage_id=record.stage_id)
        case StageRefusal.EXHAUSTED:
            # Only a stage with a limit can be exhausted.
            assert record.max_downloads is not None
            return StageExhaustedError(
                stage_id=record.stage_id,
                max_downloads=record.max_downloads,
            )
        case StageRefusal.LISTENER_NOT_ALLOWED:
            return StageListenerNotAllowedError(
                stage_id=record.stage_id,
                listener_id=listener_id,
            )


class StagingService(StagingServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        payloads_service: PayloadsService,
        assets_service: AssetsService,
        listeners_service: ListenersService,
        stages_database: StagesDatabase,
    ) -> None:
        self._events_service = events_service
        self._payloads_service = payloads_service
        self._assets_service = assets_service
        self._listeners_service = listeners_service
        self._stages_database = stages_database
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Staging Service"

    def __repr__(self) -> str:
        return "StagingService()"

    def _resolve_resource(
        self,
        source_type: StageSourceType,
        resource_id: str | uuid.UUID,
    ) -> Payload | Asset:
        if source_type is StageSourceType.PAYLOAD:
            return self._payloads_service.get(resource_id=resource_id)
        return self._assets_service.get(resource_id=resource_id)

    def _validate_allowed_listener_ids(
        self,
        allowed_listener_ids: Iterable[str | uuid.UUID],
    ) -> frozenset[uuid.UUID]:
        resolved: set[uuid.UUID] = set()
        for listener_id in allowed_listener_ids:
            listener = self._listeners_service.get(listener_id=listener_id)
            resolved.add(listener.listener_id)
        if not resolved:
            raise InvalidStageAllowedListenersError()
        return frozenset(resolved)

    def _to_stage(self, record: StageRecord) -> Stage:
        return Stage(
            record=record,
            payloads_service=self._payloads_service,
            assets_service=self._assets_service,
        )

    async def _require(self, stage_id: str | uuid.UUID) -> StageRecord:
        parsed_stage_id = parse_uuid(value=stage_id)
        record = None
        if parsed_stage_id is not None:
            record = await _convert_database_errors(
                operation="retrieve the stage",
                coro=self._stages_database.find(stage_id=parsed_stage_id),
            )
        if record is None:
            raise StageNotFoundError(identifier=stage_id)
        return record

    async def _find_by_key(self, key: str) -> StageRecord | None:
        return await _convert_database_errors(
            operation="retrieve the stage by key",
            coro=self._stages_database.find_by_key(key=key.lstrip("/")),
        )

    async def _resolve(self, identifier: str | uuid.UUID) -> StageRecord:
        if isinstance(identifier, str):
            record = await self._find_by_key(key=identifier)
            if record is not None:
                return record
        return await self._require(stage_id=identifier)

    @log_and_propagate_error_on_service_method
    async def create(
        self,
        source_type: StageSourceType,
        resource_id: str | uuid.UUID,
        key: str | None = None,
        name: str | None = None,
        description: str = "",
        allowed_listener_ids: Iterable[str | uuid.UUID] | None = None,
        max_downloads: int | None = None,
        enabled: bool = True,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> Stage:
        resolved_source_type = StageSourceType(source_type)
        resource = self._resolve_resource(
            source_type=resolved_source_type,
            resource_id=resource_id,
        )

        if name is not None:
            _require_json_encodable(value=name, field_name="name")
        _require_json_encodable(value=description, field_name="description")
        plain_stage_data: dict[str, JsonValue] = {}
        if stage_data is not None:
            plain_stage_data = _to_plain_json(value=stage_data, field_name="stage_data")

        normalized_key: str | None = None
        if key is not None:
            normalized_key = _normalize_and_validate_key(key=key)

        resolved_listeners: frozenset[uuid.UUID] | None = None
        if allowed_listener_ids is not None:
            resolved_listeners = self._validate_allowed_listener_ids(
                allowed_listener_ids=allowed_listener_ids
            )

        validated_max_downloads: int | None = None
        if max_downloads is not None:
            validated_max_downloads = _validate_max_downloads(
                max_downloads=max_downloads
            )

        record = StageRecord(
            stage_id=uuid.uuid4(),
            source_type=resolved_source_type,
            resource_id=resource.resource_id,
            key=normalized_key,
            name=generate_random_human_readable_name() if name is None else name,
            description=description,
            allowed_listener_ids=resolved_listeners,
            max_downloads=validated_max_downloads,
            enabled=enabled,
            download_count=0,
            reset_generation=0,
            stage_data=plain_stage_data,
            datetime_created=utc_now(),
            datetime_last_served=None,
        )
        try:
            record = await self._stages_database.create(record=record)
        except DatabaseIntegrityError:
            # The key is the only unique value that a caller chooses.
            assert normalized_key is not None
            raise DuplicateStageKeyError(key=normalized_key) from None
        except BaseDatabaseError as exc:
            raise StagingDatabaseError(
                operation="create the stage", underlying_error=exc.message
            ) from exc
        stage = self._to_stage(record=record)

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.STAGE_CREATED,
                message=f"Created stage: {stage}",
                data=stage.to_json(),
            )
        )
        self._logger.info("Created stage: {}", stage)
        self._logger.debug("- {!r}", stage)
        return stage

    @log_and_propagate_error_on_service_method
    async def get(self, stage_id: str | uuid.UUID) -> Stage:
        stage = self._to_stage(record=await self._require(stage_id=stage_id))
        self._logger.debug("Retrieved stage: {!r}", stage)
        return stage

    @log_and_propagate_error_on_service_method
    async def get_by_key(self, key: str) -> Stage:
        record = await self._find_by_key(key=key)
        if record is None:
            raise StageNotFoundError(identifier=key)
        stage = self._to_stage(record=record)
        self._logger.debug("Retrieved stage by key '{}': {!r}", key, stage)
        return stage

    @log_and_propagate_error_on_service_method
    async def get_all(
        self,
        resource_id: str | uuid.UUID | None = None,
        enabled: bool | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: StageSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Stage]:
        check_page(limit=limit, offset=offset)

        parsed_resource_id = None
        if resource_id is not None:
            parsed_resource_id = parse_uuid(value=resource_id)
            if parsed_resource_id is None:
                self._logger.debug(
                    "Retrieved no stages: resource ID filter {} is not a valid UUID",
                    resource_id,
                )
                return []

        records = await _convert_database_errors(
            operation="retrieve all stages",
            coro=self._stages_database.get_all(
                resource_id=parsed_resource_id,
                enabled=enabled,
                ids=None if ids is None else parse_uuids(values=ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )
        self._logger.debug("Retrieved stages ({} stage(s) found)", len(records))
        return [self._to_stage(record=record) for record in records]

    @log_and_propagate_error_on_service_method
    async def update(
        self,
        stage_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key: str | None | MISSING = MISSING,
        allowed_listener_ids: Iterable[str | uuid.UUID] | None | MISSING = MISSING,
        max_downloads: int | None | MISSING = MISSING,
        enabled: bool | None = None,
        reset_download_count: bool = False,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> Stage:
        # Looked up first so that an unknown stage is reported before invalid values.
        record = await self._require(stage_id=stage_id)

        if name is not None:
            _require_json_encodable(value=name, field_name="name")
        if description is not None:
            _require_json_encodable(value=description, field_name="description")
        plain_stage_data: dict[str, JsonValue] | None = None
        if stage_data is not None:
            plain_stage_data = _to_plain_json(value=stage_data, field_name="stage_data")

        new_key = key
        if key is not MISSING and key is not None:
            new_key = _normalize_and_validate_key(key=key)

        new_allowed_listeners: frozenset[uuid.UUID] | None | MISSING = MISSING
        if allowed_listener_ids is None:
            new_allowed_listeners = None
        elif allowed_listener_ids is not MISSING:
            new_allowed_listeners = self._validate_allowed_listener_ids(
                allowed_listener_ids=allowed_listener_ids
            )

        if max_downloads is not MISSING and max_downloads is not None:
            _validate_max_downloads(max_downloads=max_downloads)

        try:
            record, updated = await self._stages_database.update(
                stage_id=record.stage_id,
                name=name,
                description=description,
                key=new_key,
                allowed_listener_ids=new_allowed_listeners,
                max_downloads=max_downloads,
                enabled=enabled,
                reset_download_count=reset_download_count,
                stage_data=plain_stage_data,
            )
        except DatabaseIntegrityError:
            assert isinstance(new_key, str)
            raise DuplicateStageKeyError(key=new_key) from None
        except BaseDatabaseError as exc:
            raise StagingDatabaseError(
                operation="update the stage", underlying_error=exc.message
            ) from exc
        if record is None:
            raise StageNotFoundError(identifier=stage_id)

        stage = self._to_stage(record=record)
        if updated:
            run_async_background_task(
                coroutine=self._events_service.trigger(
                    event_type=EventType.STAGE_UPDATED,
                    message=f"Updated stage: {stage}",
                    data=stage.to_json(),
                )
            )
            self._logger.info("Updated stage: {}", stage)
            self._logger.debug("- {!r}", stage)

        return stage

    @log_and_propagate_error_on_service_method
    async def delete(self, stage_id: str | uuid.UUID) -> None:
        parsed_stage_id = parse_uuid(value=stage_id)
        record = None
        if parsed_stage_id is not None:
            record = await _convert_database_errors(
                operation="delete the stage",
                coro=self._stages_database.delete(stage_id=parsed_stage_id),
            )
        if record is None:
            raise StageNotFoundError(identifier=stage_id)
        stage = self._to_stage(record=record)

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.STAGE_DELETED,
                message=f"Deleted stage: {stage}",
                data=stage.to_json(),
            )
        )
        self._logger.info("Deleted stage: {}", stage)
        self._logger.debug("- {!r}", stage)

    @log_and_propagate_error_on_service_method
    async def consume(
        self,
        identifier: str | uuid.UUID,
        listener_id: str | uuid.UUID | None = None,
        metadata: dict[str, JsonValue] | None = None,
    ) -> StageDelivery:
        # Validate and copy caller metadata before reserving any download slot.
        if metadata is not None:
            _require_json_encodable(value=metadata, field_name="metadata")
            try:
                copied_metadata = copy.deepcopy(metadata)
            except Exception:
                raise InvalidStageDataError(field_name="metadata") from None
        else:
            copied_metadata = {}

        record = await self._resolve(identifier=identifier)
        parsed_listener_id = (
            parse_uuid(value=listener_id) if listener_id is not None else None
        )
        # Refused early, before anything is read from disk. The reservation checks the
        # same again on the locked row.
        refusal = record.refusal(listener_id=parsed_listener_id)
        if refusal is not None:
            raise _refusal_error(
                refusal=refusal, record=record, listener_id=listener_id
            )

        # Unlike `create` (where a missing resource is invalid caller input and
        # `ResourceNotFoundError` propagates directly), here an already-registered stage
        # lost its backing resource, so convert it into `StageResourceMissingError`.
        try:
            resource = self._resolve_resource(
                source_type=record.source_type,
                resource_id=record.resource_id,
            )
        except ResourceNotFoundError:
            raise StageResourceMissingError(
                stage_id=record.stage_id,
                source_type=str(record.source_type),
                resource_id=record.resource_id,
            ) from None

        if not resource.exists_on_disk:
            raise StageResourceMissingError(
                stage_id=record.stage_id,
                source_type=str(record.source_type),
                resource_id=record.resource_id,
            )

        # Count the download before any I/O, so concurrent callers cannot pass
        # `max_downloads` while a directory is packed.
        reservation, cancelled = await _await_uninterruptible(
            _convert_database_errors(
                operation="reserve a stage download",
                coro=self._stages_database.reserve_download(
                    stage_id=record.stage_id,
                    listener_id=parsed_listener_id,
                ),
            )
        )
        if reservation is None:
            if cancelled is not None:
                raise cancelled
            raise StageNotFoundError(identifier=identifier)
        record, refusal = reservation
        if refusal is not None:
            if cancelled is not None:
                raise cancelled
            raise _refusal_error(
                refusal=refusal, record=record, listener_id=listener_id
            )

        # The generation of the download this call holds, or None once it holds none.
        held_generation: int | None = record.reset_generation
        delivery: StageDelivery | None = None
        try:
            if cancelled is not None:
                raise cancelled
            delivery = await self._build_delivery(record=record, resource=resource)
            confirmation, cancelled = await _await_uninterruptible(
                _convert_database_errors(
                    operation="confirm a stage download",
                    coro=self._stages_database.confirm_download(
                        stage_id=record.stage_id,
                        listener_id=parsed_listener_id,
                        reset_generation=record.reset_generation,
                    ),
                )
            )
            if confirmation is None:
                held_generation = None
            else:
                record, refusal = confirmation
                # A refused confirm gave the download back. A successful one can have
                # counted it in a newer generation.
                held_generation = None if refusal else record.reset_generation
            if cancelled is not None:
                raise cancelled
            if confirmation is None:
                raise StageNotFoundError(identifier=identifier)
            if refusal is not None:
                raise _refusal_error(
                    refusal=refusal, record=record, listener_id=listener_id
                )
        except BaseException:
            if delivery is not None:
                delivery.close()
            if held_generation is not None:
                await self._release_download(
                    stage_id=record.stage_id, reset_generation=held_generation
                )
            raise

        stage = self._to_stage(record=record)
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.STAGE_SERVED,
                message=f"Served stage: {stage}",
                data={
                    "stage": stage.to_json(),
                    "listener_id": (
                        None if parsed_listener_id is None else str(parsed_listener_id)
                    ),
                    "metadata": copied_metadata,
                },
            )
        )
        self._logger.info(
            "Served stage {} (download {}/{})",
            stage,
            stage.download_count,
            stage.max_downloads if stage.max_downloads is not None else "unlimited",
        )
        return delivery

    async def _release_download(
        self, stage_id: uuid.UUID, reset_generation: int
    ) -> None:
        try:
            _, cancelled = await _await_uninterruptible(
                self._stages_database.release_download(
                    stage_id=stage_id, reset_generation=reset_generation
                )
            )
        except BaseDatabaseError:
            # Not raised: the caller gets the error that made it give the download back.
            self._logger.exception(
                "Failed to release a download of stage '{}'; it stays counted",
                stage_id,
            )
            return
        if cancelled is not None:
            raise cancelled

    async def _build_delivery(
        self,
        record: StageRecord,
        resource: Payload | Asset,
    ) -> StageDelivery:
        download_name = sanitize_stage_filename(
            name=resource.name,
            resource_id=resource.resource_id,
        )
        if resource.is_directory:
            try:
                spool, size = await asyncio.to_thread(
                    pack_directory_to_spool, resource.path
                )
            except _RESOURCE_MISSING_ERRORS:
                raise StageResourceMissingError(
                    stage_id=record.stage_id,
                    source_type=str(record.source_type),
                    resource_id=record.resource_id,
                ) from None
            return StageDelivery(
                stage_id=record.stage_id,
                key=record.key,
                source_type=record.source_type,
                resource_id=record.resource_id,
                size=size,
                filename=f"{download_name}.zip",
                content_type="application/zip",
                is_archive=True,
                spool=spool,
            )

        try:
            size = await asyncio.to_thread(stat_stage_file_size, resource.path)
        except _RESOURCE_MISSING_ERRORS:
            raise StageResourceMissingError(
                stage_id=record.stage_id,
                source_type=str(record.source_type),
                resource_id=record.resource_id,
            ) from None

        return StageDelivery(
            stage_id=record.stage_id,
            key=record.key,
            source_type=record.source_type,
            resource_id=record.resource_id,
            size=size,
            filename=download_name,
            content_type="application/octet-stream",
            is_archive=False,
            file_path=resource.path,
        )
