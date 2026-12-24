from pydantic import UUID4, BaseModel, ConfigDict, Field, JsonValue

from consortium.api.models.enums import UserPermissions
from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH


class AgentTaskRequestBodyModel(BaseModel):
    """Command and arguments in a task request."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    command: str
    arguments: dict[str, JsonValue] | list[JsonValue]


class CreateUserAccountRequestBodyModel(BaseModel):
    """Initial credentials and role assignment for a new account."""

    username: str
    password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)
    role_id: UUID4


class CreateRoleRequestBodyModel(BaseModel):
    """Name, optional description and initial permissions of a new role."""

    name: str
    description: str = ""
    permissions: list[UserPermissions]


class CreateListenerRequestBodyModel(BaseModel):
    """Listener template options and separate display name and description."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    options: dict[str, JsonValue]
    name: str | None = None
    description: str = ""


class CreateAgentGeneratorRequestBodyModel(BaseModel):
    """Generator template options and separate display name and description."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    options: dict[str, JsonValue]
    name: str | None = None
    description: str = ""


class UpdateAgentRequestBodyModel(BaseModel):
    """Partial update to an agent's display name and description."""

    name: str | None = None
    description: str | None = None


class UpdateAgentGeneratorRequestBodyModel(BaseModel):
    """Generator changes. Omitted parameter keys retain their current values."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    name: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] | None = None


class UpdateListenerRequestBodyModel(BaseModel):
    """Listener changes. Omitted parameter keys retain their current values."""

    # NaN and infinity cannot be written back as JSON.
    model_config = ConfigDict(allow_inf_nan=False)

    name: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] | None = None


class UpdateDisplayNameRequestBodyModel(BaseModel):
    """New display name for one session. The account username stays unchanged."""

    display_name: str


class UpdateRepositoryResourceRequestBodyModel(BaseModel):
    """Changes to a resource's display metadata. Content and attribution stay unchanged."""

    name: str | None = None
    description: str | None = None
