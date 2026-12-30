from typing import Any
from uuid import UUID

from pydantic import (
    UUID4,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
)
from pydantic_core import PydanticSerializationError, to_json

from consortium.api.models.enums import (
    CredentialStatus,
    CredentialType,
    StageSourceType,
    UserPermissions,
)
from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH


# JSON can escape half of a surrogate pair, which UTF-8 cannot encode. Once stored, no
# response that contains it could be sent, such as a list for every user.
class RequestModel(BaseModel):
    # On the fields and not on the model, which would make FastAPI ignore the
    # `allow_inf_nan` of the models below.
    @field_validator("*")
    @classmethod
    def _require_encodable(cls, value: Any) -> Any:
        try:
            to_json(value)
        except PydanticSerializationError:
            raise ValueError(
                "Text must not have characters that UTF-8 cannot encode."
            ) from None
        return value


class AgentTaskRequestBodyModel(RequestModel):
    """Command and arguments in a task request."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    command: str
    arguments: dict[str, JsonValue]


class CreateUserAccountRequestBodyModel(RequestModel):
    """Initial credentials and role assignment for a new account."""

    username: str
    password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)
    role_id: UUID4


class CreateRoleRequestBodyModel(RequestModel):
    """Name, optional description and initial permissions of a new role."""

    name: str
    description: str = ""
    permissions: list[UserPermissions]


class CreateListenerRequestBodyModel(RequestModel):
    """Listener template to create from, its options, and separate display metadata."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    listener_template_id: UUID4
    options: dict[str, JsonValue]
    name: str | None = None
    description: str = ""


class CreateAgentGeneratorRequestBodyModel(RequestModel):
    """Agent template to create from, its options, and separate display metadata."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    agent_template_id: UUID4
    options: dict[str, JsonValue]
    name: str | None = None
    description: str = ""


class UpdateAgentRequestBodyModel(RequestModel):
    """Partial update to an agent's display name and description."""

    name: str | None = None
    description: str | None = None


class UpdateAgentGeneratorRequestBodyModel(RequestModel):
    """Generator changes. Omitted parameter keys retain their current values."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    name: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] | None = None


class UpdateListenerRequestBodyModel(RequestModel):
    """Listener changes. Omitted parameter keys retain their current values."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    name: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] | None = None


class UpdateDisplayNameRequestBodyModel(RequestModel):
    """New display name for one session. The account username stays unchanged."""

    display_name: str


class UpdateRepositoryResourceRequestBodyModel(RequestModel):
    """Changes to a resource's display metadata. Content and attribution stay unchanged."""

    name: str | None = None
    description: str | None = None


class CredentialInputModel(RequestModel):
    """One credential in a bulk-ingest request body."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    secret: str = Field(repr=False)
    secret_type: CredentialType
    username: str | None = None
    realm: str | None = None
    status: CredentialStatus = CredentialStatus.UNVERIFIED
    description: str = ""
    tags: list[str] = []
    credential_data: dict[str, JsonValue] | None = None
    agent_id: UUID4 | None = None
    task_id: UUID | None = None
    artifact_id: UUID | None = None
    host: str | None = None
    origin: str = ""


class CreateCredentialRequestBodyModel(RequestModel):
    """A single harvested credential to ingest."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    secret: str = Field(repr=False)
    secret_type: CredentialType
    username: str | None = None
    realm: str | None = None
    status: CredentialStatus = CredentialStatus.UNVERIFIED
    description: str = ""
    tags: list[str] = []
    credential_data: dict[str, JsonValue] | None = None
    agent_id: UUID4 | None = None
    task_id: UUID | None = None
    artifact_id: UUID | None = None
    host: str | None = None
    origin: str = ""


class CreateCredentialsRequestBodyModel(RequestModel):
    """A batch of harvested credentials to ingest in one transaction."""

    items: list[CredentialInputModel]


class CreateStageRequestBodyModel(RequestModel):
    """Configuration for hosting a payload or asset as a stage."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    source_type: StageSourceType
    resource_id: UUID4
    key: str | None = None
    name: str | None = None
    description: str = ""
    allowed_listener_ids: list[UUID4] | None = None
    max_downloads: int | None = None
    enabled: bool = True
    stage_data: dict[str, JsonValue] | None = None


class UpdateStageRequestBodyModel(RequestModel):
    """Partial update to a hosted stage. Omitted fields keep their current values."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    name: str | None = None
    description: str | None = None
    key: str | None = None
    allowed_listener_ids: list[UUID4] | None = None
    max_downloads: int | None = None
    enabled: bool | None = None
    reset_download_count: bool = False
    stage_data: dict[str, JsonValue] | None = None
