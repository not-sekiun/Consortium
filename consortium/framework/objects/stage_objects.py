import uuid
from abc import abstractmethod
from collections.abc import AsyncIterator
from datetime import datetime
from types import TracebackType
from typing import TYPE_CHECKING, Protocol, Self

from pydantic import JsonValue

from consortium.api.models.enums import StageSourceType, StageStatus

if TYPE_CHECKING:
    from consortium.framework.agents.agent_message_models import Payload


class StageProtocol(Protocol):
    """A hosted stage managed by `StagingService`.

    A snapshot of the stage as it was when it was returned: later changes and downloads
    do not show on it. Fetch the stage again to see them.

    Attributes:
        stage_id: Unique server-assigned UUID of the stage.
        key: Optional unique opaque locator for addressing this stage, or `None`.
        name: Human-readable display name of the stage.
        description: Human-readable description of the stage.
        source_type: Whether this stage is backed by a payload or an asset.
        resource_id: Resource ID of the backing payload or asset.
        allowed_listener_ids: Listeners permitted to consume this stage, or `None` if
            any staging-enabled listener or caller may consume it.
        max_downloads: Maximum number of deliveries allowed before the stage becomes
            `EXHAUSTED`, or `None` if unlimited.
        download_count: Number of deliveries completed or acquired so far.
        enabled: Whether the stage is enabled for delivery.
        datetime_created: When the stage was created, in UTC.
        datetime_last_served: When the stage was last served, in UTC, or `None`.
        stage_data: Free-form JSON-compatible metadata attached to the stage.
    """

    stage_id: uuid.UUID
    key: str | None
    name: str
    description: str
    source_type: StageSourceType
    resource_id: uuid.UUID
    allowed_listener_ids: frozenset[uuid.UUID] | None
    max_downloads: int | None
    download_count: int
    enabled: bool
    datetime_created: datetime
    datetime_last_served: datetime | None
    stage_data: dict[str, JsonValue]

    @property
    @abstractmethod
    def status(self) -> StageStatus:
        """Current status of the stage.

        `RESOURCE_MISSING` when the backing payload or asset was deleted or is missing
        on disk, otherwise `DISABLED`, `EXHAUSTED` or `ACTIVE`.
        """

    @abstractmethod
    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the stage to a JSON-compatible dictionary."""


class StageDeliveryProtocol(Protocol):
    """A streamable delivery returned by `StagingService.consume`.

    Use as an async context manager (`async with delivery:`) or call `close()` when
    finished to release any underlying file or spooled archive immediately.

    Attributes:
        stage_id: ID of the stage that produced this delivery.
        key: Key of the stage at delivery time, or `None`.
        source_type: Whether the backing resource came from payloads or assets.
        resource_id: Resource ID of the backing payload or asset.
        size: Total size of the delivered byte stream in bytes.
        filename: Sanitized filename for the delivered content (`.zip` when archived).
        content_type: MIME type of the delivered content.
        is_archive: `True` when the backing resource was a directory packed as a zip
            archive, `False` for a single file.
    """

    stage_id: uuid.UUID
    key: str | None
    source_type: StageSourceType
    resource_id: uuid.UUID
    size: int
    filename: str
    content_type: str
    is_archive: bool

    @abstractmethod
    async def read(self) -> bytes:
        """Read the complete stage content into memory as bytes."""

    @abstractmethod
    def __aiter__(self) -> AsyncIterator[bytes]:
        """Stream the stage content as byte chunks."""

    @abstractmethod
    async def to_payload(self) -> Payload:
        """Wrap the stage content as a `Payload` suitable for task messages."""

    @abstractmethod
    def close(self) -> None:
        """Release any open backing file or temporary archive."""

    @abstractmethod
    async def __aenter__(self) -> Self:
        """Enter the async context manager, returning this delivery."""

    @abstractmethod
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the delivery on exit from the async context manager."""
