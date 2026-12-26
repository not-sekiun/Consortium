from enum import StrEnum

from pydantic import BaseModel, JsonValue

from consortium.server.models.agent_template_models import (
    PersistentAgentTemplateReferenceModel,
)
from consortium.server.models.listener_and_agent_reference_models import (
    PersistentAgentReferenceModel,
)
from consortium.server.models.user_account_models import (
    PersistentUserAccountReferenceModel,
)


class RepositoryName(StrEnum):
    """The server's repositories, each a directory of resources whose metadata shares
    the `repository_resources` table, partitioned by this name.
    """

    ASSETS = "assets"
    ARTIFACTS = "artifacts"
    PAYLOADS = "payloads"


# Persisted `data` payload stored in the `repository_resources` table for assets.
class PersistentAssetDataModel(BaseModel):
    # `user_account` holds the immutable point-in-time reference recorded at upload. It
    # is nullable and defaults to `None` so that assets created outside of the REST API
    # (for example directly by a plugin) that do not attribute an uploading account, as
    # well as legacy resources whose `data` field predates this attribution, still
    # validate.
    user_account: PersistentUserAccountReferenceModel | None = None


# Persisted `data` payload stored in the `repository_resources` table for artifacts.
class PersistentArtifactDataModel(BaseModel):
    # `agent` holds the immutable point-in-time reference recorded at creation. It is
    # nullable and defaults to `None` so that artifacts created outside of the agent file
    # manager service (for example directly by a plugin) that do not attribute a
    # producing agent, as well as legacy resources whose `data` field predates this
    # attribution, still validate.
    agent: PersistentAgentReferenceModel | None = None


# Persisted `data` payload stored in the `repository_resources` table for payloads.
class PersistentPayloadDataModel(BaseModel):
    agent_template: PersistentAgentTemplateReferenceModel
    # Recorded so that an agent registering by payload ID resolves its agent type even
    # when the template that built the payload is no longer loaded.
    agent_type: str
    build_parameters: dict[str, JsonValue]
    payload_data: dict[str, JsonValue]
