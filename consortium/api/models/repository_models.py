from datetime import datetime

from pydantic import UUID4, BaseModel, JsonValue

from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.user_account_models import LiveUserAccountReferenceModel


class RepositoryResourceModel(BaseModel):
    resource_id: UUID4
    name: str
    description: str
    size: int | None
    exists_on_disk: bool
    datetime_created: datetime
    # `datetime_modified` is read from the resource's mtime on disk, so it is null for
    # exactly the same reason `size` is: the resource is tracked by the repository but
    # its file or directory is not present on disk to stat.
    datetime_modified: datetime | None
    md5_checksum: str | None
    is_directory: bool
    data: dict[str, JsonValue]


# The point-in-time references a repository resource records when it is created, as
# served to clients. They mirror the server's on-disk reference formats
# (`consortium.server.models.*.Persistent*ReferenceModel`), which stay with the server.


# The account that uploaded an asset, and its username and the name of its role at upload.
class RecordedUserAccountReferenceModel(BaseModel):
    user_account_id: str
    username: str
    role: str


# The agent that produced an artifact. The agent type is recorded by name only.
class RecordedAgentReferenceModel(BaseModel):
    agent_id: str
    name: str
    agent_type: str


# The agent template that generated a payload. `label` is its persistent identifier.
class RecordedAgentTemplateReferenceModel(BaseModel):
    label: str
    name: str


# A resource's recorded reference (`user_account`, `agent`) is absent from resources
# created without one (for example by a plugin) and from resources stored before
# attribution existed, so it defaults to `None`. The `resolved_*` field is the live
# resolution of that reference, always sent, and `None` when it cannot be resolved.
class ResolvedAssetDataModel(BaseModel):
    user_account: RecordedUserAccountReferenceModel | None = None
    resolved_user_account: LiveUserAccountReferenceModel | None


class AssetModel(RepositoryResourceModel):
    data: ResolvedAssetDataModel


class ResolvedArtifactDataModel(BaseModel):
    agent: RecordedAgentReferenceModel | None = None
    resolved_agent: AgentModel | None


class ArtifactModel(RepositoryResourceModel):
    data: ResolvedArtifactDataModel


class ResolvedPayloadDataModel(BaseModel):
    agent_template: RecordedAgentTemplateReferenceModel
    build_parameters: dict[str, JsonValue]
    payload_data: dict[str, JsonValue]
    resolved_agent_template: AgentTemplateModel | None


class PayloadModel(RepositoryResourceModel):
    data: ResolvedPayloadDataModel
