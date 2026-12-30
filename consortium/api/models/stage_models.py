from datetime import datetime
from typing import Literal

from pydantic import UUID4, BaseModel, JsonValue

from consortium.api.models.enums import StageSourceType, StageStatus

StageSort = Literal["datetime_created", "-datetime_created", "name", "-name"]
"""The order of a list of stages: a field, or `-field` for descending."""


class StageModel(BaseModel):
    """Hosted stage metadata returned by `/api/stages`."""

    stage_id: UUID4
    key: str | None
    name: str
    description: str
    source_type: StageSourceType
    resource_id: UUID4
    allowed_listener_ids: list[UUID4] | None
    max_downloads: int | None
    download_count: int
    enabled: bool
    status: StageStatus
    datetime_created: datetime
    datetime_last_served: datetime | None
    stage_data: dict[str, JsonValue]
