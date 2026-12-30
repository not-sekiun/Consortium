from datetime import datetime
from typing import Literal

from pydantic import UUID4, BaseModel, JsonValue

from consortium.api.models.agent_template_models import AgentTemplateReferenceModel
from consortium.api.models.listener_and_agent_reference_models import (
    AgentReferenceModel,
)
from consortium.api.models.user_account_models import UserAccountModel

AssetSort = Literal[
    "datetime_created",
    "-datetime_created",
    "name",
    "-name",
]
"""The order of a list of assets: a field, or `-field` for descending."""


ArtifactSort = Literal[
    "datetime_created",
    "-datetime_created",
    "name",
    "-name",
]
"""The order of a list of artifacts: a field, or `-field` for descending."""


PayloadSort = Literal[
    "datetime_created",
    "-datetime_created",
    "name",
    "-name",
]
"""The order of a list of payloads: a field, or `-field` for descending."""


class RepositoryResourceModel(BaseModel):
    """Metadata for a file or directory tracked by the repository.

    `size` is measured in bytes and sums file sizes for directories.
    A record can outlive its content. When `exists_on_disk` is false,
    `size`, `datetime_modified` and `md5_checksum` can be `None`.
    """

    resource_id: UUID4
    name: str
    description: str
    size: int | None
    exists_on_disk: bool
    datetime_created: datetime
    datetime_modified: datetime | None
    md5_checksum: str | None
    is_directory: bool
    data: dict[str, JsonValue]


class RecordedUserAccountReferenceModel(BaseModel):
    """Uploader's account ID, username and role name at the time of upload."""

    user_account_id: str
    username: str
    role: str


class RecordedAgentReferenceModel(BaseModel):
    """Originating agent's ID, name and type name when the artifact was recorded."""

    agent_id: str
    name: str
    agent_type: str


class RecordedAgentTemplateReferenceModel(BaseModel):
    """Template name and persistent label recorded when the payload was created."""

    label: str
    name: str


class ResolvedAssetDataModel(BaseModel):
    """Uploader information at upload time and at the time of the response.

    Both fields are `None` if no uploader was recorded. If the account was
    deleted, `user_account` retains the snapshot and `resolved_user_account`
    is `None`.
    """

    user_account: RecordedUserAccountReferenceModel | None = None
    resolved_user_account: UserAccountModel | None


class AssetModel(RepositoryResourceModel):
    """Asset metadata with any available uploader information."""

    data: ResolvedAssetDataModel


class ResolvedArtifactDataModel(BaseModel):
    """Recorded origin of an artifact and a reference to the current agent.

    `agent` is `None` if no origin was recorded. `resolved_agent` is `None`
    when the server cannot match the record to a registered agent. Get that agent
    by its ID for the rest of its details.
    """

    agent: RecordedAgentReferenceModel | None = None
    resolved_agent: AgentReferenceModel | None


class ArtifactModel(RepositoryResourceModel):
    """Artifact metadata with any available information about its origin."""

    data: ResolvedArtifactDataModel


class ResolvedPayloadDataModel(BaseModel):
    """Recorded template, agent type and build metadata for a payload.

    `resolved_agent_template` refers to the currently loaded template with the
    recorded label, or is `None` if no such template is loaded. Get that template
    by its ID for the rest of its details.
    """

    agent_template: RecordedAgentTemplateReferenceModel
    agent_type: str
    build_parameters: dict[str, JsonValue]
    payload_data: dict[str, JsonValue]
    resolved_agent_template: AgentTemplateReferenceModel | None


class PayloadModel(RepositoryResourceModel):
    """Payload metadata with its recorded template and build information."""

    data: ResolvedPayloadDataModel
