import uuid
from abc import abstractmethod
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue

from consortium.api.models.enums import StageSourceType

if TYPE_CHECKING:
    from consortium.api.models.stage_models import StageSort
    from consortium.framework.objects.stage_objects import (
        StageDeliveryProtocol,
        StageProtocol,
    )


class StagingServiceProtocol(Protocol):
    """Manages hosted stages backed by payloads or assets.

    Stages live in a listener-agnostic global pool and can be consumed by listeners
    (for transport-level staging) as well as agent capabilities and hooks (for
    session-level staging). Lifecycle changes emit `STAGE_CREATED`, `STAGE_UPDATED`,
    `STAGE_DELETED`, and `STAGE_SERVED` events.

    Stages are stored in the database and survive a server restart. A returned stage
    is a snapshot: it does not change when the stored stage does.
    """

    @abstractmethod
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
    ) -> StageProtocol:
        """Create and register a new hosted stage.

        Args:
            source_type: Whether `resource_id` refers to a payload or an asset.
            resource_id: ID of the existing payload or asset to serve.
            key: Optional unique opaque locator for addressing this stage (for example
                `"static/app.bin"` or `"win-x64"`). Leading slashes are stripped, and
                the rest can be at most 2048 UTF-8 bytes.
            name: Human-readable display name. When `None`, a random name is generated.
            description: Optional human-readable description.
            allowed_listener_ids: Optional non-empty collection of listener IDs
                permitted to serve this stage. When `None`, any listener or caller may
                consume it.
            max_downloads: Optional positive integer cap on deliveries before the stage
                becomes `EXHAUSTED`, at most 2147483647. When `None`, deliveries are
                unlimited.
            enabled: Whether the stage starts enabled. Defaults to `True`.
            stage_data: Optional free-form JSON-compatible metadata.

        Returns:
            The newly created stage.

        Raises:
            ResourceNotFoundError: If no payload or asset with `resource_id` exists.
            ListenerNotFoundError: If any ID in `allowed_listener_ids` does not refer
                to an existing listener.
            InvalidStageKeyError: If `key` is invalid.
            DuplicateStageKeyError: If another stage already uses `key`.
            InvalidStageMaxDownloadsError: If `max_downloads` is not a positive integer
                of at most 2147483647.
            InvalidStageAllowedListenersError: If `allowed_listener_ids` is empty.
            InvalidStageDataError: If `name`, `description`, or `stage_data` cannot be
                encoded as JSON/UTF-8.
            StagingDatabaseError: If the stage cannot be stored.
        """

    @abstractmethod
    async def get(self, stage_id: str | uuid.UUID) -> StageProtocol:
        """Return a registered stage by its stage ID.

        Args:
            stage_id: The UUID of the stage to retrieve.

        Returns:
            The matching stage.

        Raises:
            StageNotFoundError: If no stage with `stage_id` exists.
            StagingDatabaseError: If the database cannot be read.
        """

    @abstractmethod
    async def get_by_key(self, key: str) -> StageProtocol:
        """Return a registered stage by its opaque key.

        Args:
            key: The stage key to look up (leading slashes are ignored).

        Returns:
            The matching stage.

        Raises:
            StageNotFoundError: If no stage with `key` exists.
            StagingDatabaseError: If the database cannot be read.
        """

    @abstractmethod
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
    ) -> list[StageProtocol]:
        """Return the stages that match every filter, sorted and then paged.

        Without arguments, every stage is returned, oldest first.

        Args:
            resource_id: Only stages of this payload or asset. A value that is not a
                valid UUID matches no stages.
            enabled: Only enabled stages when `True`, only disabled ones when `False`.
            ids: Only stages with these IDs. An empty collection matches no stages.
                IDs that no stage has, and values that are not valid UUIDs, are left
                out.
            id_prefix: Only stages whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no stages.
            search: Only stages whose name, description or key contains this text,
                ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores
                case. Stages with the same value are ordered by ID.
            limit: The most stages to return. When `None`, all matching stages are
                returned.
            offset: How many matching stages to skip, in the order of `sort`.
                Stages created, deleted or renamed between two calls can shift a page.

        Returns:
            The matching stages. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            StagingDatabaseError: If the database cannot be read.
        """

    @abstractmethod
    async def update(
        self,
        stage_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key: str | None = ...,
        allowed_listener_ids: Iterable[str | uuid.UUID] | None = ...,
        max_downloads: int | None = ...,
        enabled: bool | None = None,
        reset_download_count: bool = False,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> StageProtocol:
        """Update a stage's mutable configuration.

        For nullable fields (`key`, `allowed_listener_ids`, `max_downloads`), omitting
        the argument keeps the current value, while passing `None` clears it.

        Args:
            stage_id: The UUID of the stage to update.
            name: New display name, or `None` to leave unchanged.
            description: New description, or `None` to leave unchanged.
            key: New unique key of at most 2048 UTF-8 bytes, `None` to clear, or omit
                to leave unchanged.
            allowed_listener_ids: New non-empty listener ID set, `None` to allow any
                listener, or omit to leave unchanged.
            max_downloads: New positive integer cap, `None` for unlimited, or omit to
                leave unchanged.
            enabled: New enabled flag, or `None` to leave unchanged.
            reset_download_count: When `True`, resets `download_count` to `0`.
            stage_data: Replacement free-form JSON metadata, or `None` to leave
                unchanged.

        Returns:
            The updated stage.

        Raises:
            StageNotFoundError: If no stage with `stage_id` exists.
            ListenerNotFoundError: If any ID in `allowed_listener_ids` does not refer
                to an existing listener.
            InvalidStageKeyError: If `key` is invalid.
            DuplicateStageKeyError: If another stage already uses `key`.
            InvalidStageMaxDownloadsError: If `max_downloads` is not a positive integer
                of at most 2147483647.
            InvalidStageAllowedListenersError: If `allowed_listener_ids` is empty.
            InvalidStageDataError: If `name`, `description`, or `stage_data` cannot be
                encoded as JSON/UTF-8.
            StagingDatabaseError: If the stage cannot be stored.
        """

    @abstractmethod
    async def delete(self, stage_id: str | uuid.UUID) -> None:
        """Delete a registered stage.

        Args:
            stage_id: The UUID of the stage to delete.

        Raises:
            StageNotFoundError: If no stage with `stage_id` exists.
            StagingDatabaseError: If the stage cannot be deleted.
        """

    @abstractmethod
    async def consume(
        self,
        identifier: str | uuid.UUID,
        listener_id: str | uuid.UUID | None = None,
        metadata: dict[str, JsonValue] | None = None,
    ) -> StageDeliveryProtocol:
        """Acquire a delivery of a stage by key or stage ID.

        Validates that the stage is active, permitted for `listener_id`, and backed by
        an existing resource on disk, then atomically increments `download_count`
        before streaming or archiving begins. If preparing the delivery fails before
        this method returns, the download count increment is rolled back.

        Args:
            identifier: Stage key or stage UUID.
            listener_id: ID of the listener serving this delivery, if any. Required
                when the stage restricts `allowed_listener_ids`.
            metadata: Optional JSON-compatible delivery metadata (such as `remote_ip`)
                included in the emitted `STAGE_SERVED` event. Keep this small, as it is
                broadcast to all event subscribers.

        Returns:
            A `StageDeliveryProtocol` handle for reading or streaming the stage bytes.

        Raises:
            StageNotFoundError: If no stage matches `identifier`.
            StageDisabledError: If the stage is currently disabled.
            StageExhaustedError: If the stage has reached `max_downloads`.
            StageListenerNotAllowedError: If the stage restricts listeners and
                `listener_id` is absent or not permitted.
            StageResourceMissingError: If the backing payload or asset was deleted or
                is missing on disk.
            InvalidStageDataError: If `metadata` cannot be copied or encoded as
                JSON/UTF-8.
            RepositoryResourceFileSystemError: If reading or archiving the backing
                resource fails due to a filesystem error.
            StagingDatabaseError: If the stage cannot be read or its download count
                cannot be written.
        """
