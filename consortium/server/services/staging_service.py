import asyncio
import copy
import uuid
from collections.abc import Collection, Iterable
from typing import Any

from loguru import logger
from pydantic import JsonValue
from pydantic_core import PydanticSerializationError, to_json

from consortium.api.models.enums import EventType, StageSourceType
from consortium.api.models.stage_models import StageSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.utils import utc_now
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
from consortium.framework.services.staging_service import StagingServiceProtocol
from consortium.server.objects.asset_objects import Asset
from consortium.server.objects.payload_objects import Payload
from consortium.server.objects.stage_objects import (
    Stage,
    StageDelivery,
    pack_directory_to_spool,
    sanitize_stage_filename,
    stat_stage_file_size,
)
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.events_service import EventsService
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, parse_uuid

# Sentinel distinguishing an omitted nullable update argument from an explicit `None`
# that clears the field.
_UNSET = sentinel("_UNSET")

_RESOURCE_MISSING_ERRORS = (FileNotFoundError, NotADirectoryError)


def _require_json_encodable(value: Any, field_name: str) -> None:
    try:
        to_json(value, inf_nan_mode="null")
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
    ):
        raise InvalidStageMaxDownloadsError(max_downloads=max_downloads)
    return max_downloads


class StagingService(StagingServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        payloads_service: PayloadsService,
        assets_service: AssetsService,
        listeners_service: ListenersService,
    ) -> None:
        self._events_service = events_service
        self._payloads_service = payloads_service
        self._assets_service = assets_service
        self._listeners_service = listeners_service
        self._stages: dict[str, Stage] = {}
        self._stages_by_key: dict[str, Stage] = {}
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

    def _require(self, stage_id: str | uuid.UUID) -> Stage:
        canonical_stage_id = canonicalize_uuid(value=stage_id)
        if canonical_stage_id is None or canonical_stage_id not in self._stages:
            raise StageNotFoundError(identifier=stage_id)
        return self._stages[canonical_stage_id]

    def _resolve(self, identifier: str | uuid.UUID) -> Stage:
        if isinstance(identifier, str):
            lookup_key = identifier.lstrip("/")
            stage = self._stages_by_key.get(lookup_key)
            if stage is not None:
                return stage
        canonical_stage_id = canonicalize_uuid(value=identifier)
        if canonical_stage_id is not None:
            stage = self._stages.get(canonical_stage_id)
            if stage is not None:
                return stage
        raise StageNotFoundError(identifier=identifier)

    @log_and_propagate_error_on_service_method
    def create(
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
        if stage_data is not None:
            _require_json_encodable(value=stage_data, field_name="stage_data")

        normalized_key: str | None = None
        if key is not None:
            normalized_key = _normalize_and_validate_key(key=key)
            if normalized_key in self._stages_by_key:
                raise DuplicateStageKeyError(key=normalized_key)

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

        stage = Stage(
            source_type=resolved_source_type,
            resource_id=resource.resource_id,
            payloads_service=self._payloads_service,
            assets_service=self._assets_service,
            key=normalized_key,
            name=name,
            description=description,
            allowed_listener_ids=resolved_listeners,
            max_downloads=validated_max_downloads,
            enabled=enabled,
            stage_data=stage_data,
        )
        self._stages[str(stage.stage_id)] = stage
        if stage.key is not None:
            self._stages_by_key[stage.key] = stage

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
    def get(self, stage_id: str | uuid.UUID) -> Stage:
        stage = self._require(stage_id=stage_id)
        self._logger.debug("Retrieved stage: {!r}", stage)
        return stage

    @log_and_propagate_error_on_service_method
    def get_by_key(self, key: str) -> Stage:
        lookup_key = key.lstrip("/")
        stage = self._stages_by_key.get(lookup_key)
        if stage is None:
            raise StageNotFoundError(identifier=key)
        self._logger.debug("Retrieved stage by key '{}': {!r}", key, stage)
        return stage

    @log_and_propagate_error_on_service_method
    def get_all(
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
        stages = list(self._stages.values())
        if resource_id is not None:
            # A value that is not a UUID parses to None, which no stage hosts.
            parsed_resource_id = parse_uuid(value=resource_id)
            stages = [
                stage for stage in stages if stage.resource_id == parsed_resource_id
            ]
        if enabled is not None:
            stages = [stage for stage in stages if stage.enabled == enabled]

        stages = filter_sort_and_page_items(
            items=stages,
            get_id=lambda stage: stage.stage_id,
            get_search_texts=lambda stage: (stage.name, stage.description, stage.key),
            sort_keys={
                "datetime_created": lambda stage: stage.datetime_created,
                "name": lambda stage: stage.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved stages ({} stage(s) found)", len(stages))
        return stages

    @log_and_propagate_error_on_service_method
    def update(
        self,
        stage_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key: str | None | _UNSET = _UNSET,
        allowed_listener_ids: Iterable[str | uuid.UUID] | None | _UNSET = _UNSET,
        max_downloads: int | None | _UNSET = _UNSET,
        enabled: bool | None = None,
        reset_download_count: bool = False,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> Stage:
        stage = self._require(stage_id=stage_id)

        # Validate every requested change before mutating the stage so a rejected
        # update leaves the stage completely unchanged.
        if name is not None:
            _require_json_encodable(value=name, field_name="name")
        if description is not None:
            _require_json_encodable(value=description, field_name="description")
        if stage_data is not None:
            _require_json_encodable(value=stage_data, field_name="stage_data")

        new_key: str | None = stage.key
        key_changed = False
        if key is not _UNSET:
            if key is None:
                new_key = None
            else:
                new_key = _normalize_and_validate_key(key=key)
                existing = self._stages_by_key.get(new_key)
                if existing is not None and existing.stage_id != stage.stage_id:
                    raise DuplicateStageKeyError(key=new_key)
            key_changed = new_key != stage.key

        new_allowed_listeners: frozenset[uuid.UUID] | None = stage.allowed_listener_ids
        listeners_changed = False
        if allowed_listener_ids is not _UNSET:
            if allowed_listener_ids is None:
                new_allowed_listeners = None
            else:
                new_allowed_listeners = self._validate_allowed_listener_ids(
                    allowed_listener_ids=allowed_listener_ids
                )
            listeners_changed = new_allowed_listeners != stage.allowed_listener_ids

        new_max_downloads: int | None = stage.max_downloads
        max_downloads_changed = False
        if max_downloads is not _UNSET:
            if max_downloads is None:
                new_max_downloads = None
            else:
                new_max_downloads = _validate_max_downloads(max_downloads=max_downloads)
            max_downloads_changed = new_max_downloads != stage.max_downloads

        updated = False

        if name is not None and name != stage.name:
            stage.name = name
            updated = True
        if description is not None and description != stage.description:
            stage.description = description
            updated = True
        if key_changed:
            if stage.key is not None:
                self._stages_by_key.pop(stage.key, None)
            stage.key = new_key
            if stage.key is not None:
                self._stages_by_key[stage.key] = stage
            updated = True
        if listeners_changed:
            stage.allowed_listener_ids = new_allowed_listeners
            updated = True
        if max_downloads_changed:
            stage.max_downloads = new_max_downloads
            updated = True
        if enabled is not None and enabled != stage.enabled:
            stage.enabled = enabled
            updated = True
        if reset_download_count:
            # Bump generation whenever reset is requested so any in-flight delivery
            # reserved before the reset reconciles cleanly on completion or rollback.
            stage._reset_generation += 1
            if stage.download_count != 0:
                stage.download_count = 0
                updated = True
        if stage_data is not None:
            copied_data = copy.deepcopy(stage_data)
            if copied_data != stage.stage_data:
                stage.stage_data = copied_data
                updated = True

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
    def delete(self, stage_id: str | uuid.UUID) -> None:
        stage = self._require(stage_id=stage_id)
        del self._stages[str(stage.stage_id)]
        if stage.key is not None:
            self._stages_by_key.pop(stage.key, None)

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

        stage = self._resolve(identifier=identifier)

        if not stage.enabled:
            raise StageDisabledError(stage_id=stage.stage_id)

        if (
            stage.max_downloads is not None
            and stage.download_count >= stage.max_downloads
        ):
            raise StageExhaustedError(
                stage_id=stage.stage_id,
                max_downloads=stage.max_downloads,
            )

        canonical_listener_id = (
            canonicalize_uuid(value=listener_id) if listener_id is not None else None
        )
        if stage.allowed_listener_ids is not None:
            if (
                canonical_listener_id is None
                or uuid.UUID(canonical_listener_id) not in stage.allowed_listener_ids
            ):
                raise StageListenerNotAllowedError(
                    stage_id=stage.stage_id,
                    listener_id=listener_id,
                )

        # Unlike `create` (where a missing resource is invalid caller input and
        # `ResourceNotFoundError` propagates directly), here an already-registered stage
        # lost its backing resource, so convert it into `StageResourceMissingError`.
        try:
            resource = self._resolve_resource(
                source_type=stage.source_type,
                resource_id=stage.resource_id,
            )
        except ResourceNotFoundError:
            raise StageResourceMissingError(
                stage_id=stage.stage_id,
                source_type=str(stage.source_type),
                resource_id=stage.resource_id,
            ) from None

        if not resource.exists_on_disk:
            raise StageResourceMissingError(
                stage_id=stage.stage_id,
                source_type=str(stage.source_type),
                resource_id=stage.resource_id,
            )

        # Reserve the download slot synchronously before awaiting any I/O so concurrent
        # callers cannot overshoot `max_downloads` while a directory archive is packing.
        generation = stage._reset_generation
        stage.download_count += 1
        try:
            delivery = await self._build_delivery(stage=stage, resource=resource)
        except BaseException:
            if stage._reset_generation == generation:
                stage.download_count -= 1
            raise

        # Re-check stage state after async packing in case an operator deleted,
        # disabled, narrowed listeners, or reset the count while packing was in flight.
        if self._stages.get(str(stage.stage_id)) is not stage:
            delivery.close()
            raise StageNotFoundError(identifier=identifier)

        if not stage.enabled:
            delivery.close()
            if stage._reset_generation == generation:
                stage.download_count -= 1
            raise StageDisabledError(stage_id=stage.stage_id)

        if stage.allowed_listener_ids is not None and (
            canonical_listener_id is None
            or uuid.UUID(canonical_listener_id) not in stage.allowed_listener_ids
        ):
            delivery.close()
            if stage._reset_generation == generation:
                stage.download_count -= 1
            raise StageListenerNotAllowedError(
                stage_id=stage.stage_id,
                listener_id=listener_id,
            )

        if stage._reset_generation != generation:
            if (
                stage.max_downloads is not None
                and stage.download_count >= stage.max_downloads
            ):
                delivery.close()
                raise StageExhaustedError(
                    stage_id=stage.stage_id,
                    max_downloads=stage.max_downloads,
                )
            stage.download_count += 1

        stage.datetime_last_served = utc_now()
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.STAGE_SERVED,
                message=f"Served stage: {stage}",
                data={
                    "stage": stage.to_json(),
                    "listener_id": canonical_listener_id,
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

    async def _build_delivery(
        self,
        stage: Stage,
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
                    stage_id=stage.stage_id,
                    source_type=str(stage.source_type),
                    resource_id=stage.resource_id,
                ) from None
            return StageDelivery(
                stage_id=stage.stage_id,
                key=stage.key,
                source_type=stage.source_type,
                resource_id=stage.resource_id,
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
                stage_id=stage.stage_id,
                source_type=str(stage.source_type),
                resource_id=stage.resource_id,
            ) from None

        return StageDelivery(
            stage_id=stage.stage_id,
            key=stage.key,
            source_type=stage.source_type,
            resource_id=stage.resource_id,
            size=size,
            filename=download_name,
            content_type="application/octet-stream",
            is_archive=False,
            file_path=resource.path,
        )
