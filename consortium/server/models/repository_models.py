import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, JsonValue, RootModel

from consortium.server.models.agent_template_models import (
    PersistentAgentTemplateReferenceModel,
)
from consortium.server.models.listener_and_agent_reference_models import (
    PersistentAgentReferenceModel,
)
from consortium.server.models.user_account_models import (
    PersistentUserAccountReferenceModel,
)


# The persisted form of a repository resource, validating the entries of a repository's
# `.repository.json` metadata file as it is read back off disk. This is deliberately a
# sibling of the wire `RepositoryResourceModel` (`consortium.api.models`) rather than a
# subclass: the persisted form differs from the API form in two ways. `md5_checksum` is
# never stored (computing it is expensive and it is only used client side for download
# integrity), and `data` holds the persistent shape (e.g. `PersistentArtifactDataModel`)
# where the API models hold the resolved shape. `data` is left as free-form JSON here
# because the repository service validates it separately against its own configured data
# model, which lets a bad `data` field be reported against the specific resource that
# carries it.
class PersistentRepositoryResourceModel(BaseModel):
    # Rejects unknown keys, mirroring the metadata file being written solely by
    # `RepositoryFile.to_json`/`RepositoryDirectory.to_json`. A stray key means the file
    # was hand edited or written by an incompatible version.
    model_config = ConfigDict(extra="forbid")

    # Any UUID version is accepted. Canonically we use UUIDv4 but may consider migrating
    # to v7 in the future, so this is deliberately not `UUID4`.
    resource_id: uuid.UUID
    name: str | None
    description: str
    size: int | None
    exists_on_disk: bool
    md5_checksum: None
    datetime_created: datetime
    datetime_modified: datetime | None
    is_directory: bool
    data: dict[str, JsonValue]


class PersistentRepositoryMetadataModel(
    RootModel[dict[uuid.UUID, PersistentRepositoryResourceModel]]
):
    """The full contents of a repository's `.repository.json` metadata file, keyed by
    resource ID."""


# This data model is what is actually stored on disk in the asset services
# .repository.json
class PersistentAssetDataModel(BaseModel):
    # `user_account` holds the immutable point-in-time reference recorded at upload. It
    # is nullable and defaults to `None` so that assets created outside of the REST API
    # (for example directly by a plugin) that do not attribute an uploading account, as
    # well as legacy resources whose `data` field predates this attribution, still
    # validate.
    user_account: PersistentUserAccountReferenceModel | None = None


# This data model is what is actually stored on disk in the artifacts services
# .repository.json
class PersistentArtifactDataModel(BaseModel):
    # `agent` holds the immutable point-in-time reference recorded at creation. It is
    # nullable and defaults to `None` so that artifacts created outside of the agent file
    # manager service (for example directly by a plugin) that do not attribute a
    # producing agent, as well as legacy resources whose `data` field predates this
    # attribution, still validate.
    agent: PersistentAgentReferenceModel | None = None


# This data model is what is actually stored on disk in the payloads services
# .repository.json
class PersistentPayloadDataModel(BaseModel):
    agent_template: PersistentAgentTemplateReferenceModel
    build_parameters: dict[str, JsonValue]
    payload_data: dict[str, JsonValue]
