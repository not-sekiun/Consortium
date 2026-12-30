from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import UUID4, BaseModel, ConfigDict, Field, JsonValue

from consortium.api.models.enums import CredentialStatus, CredentialType

CredentialSort = Literal[
    "datetime_first_seen",
    "-datetime_first_seen",
    "datetime_last_seen",
    "-datetime_last_seen",
    "username",
    "-username",
]
"""The order of a list of credentials: a field, or `-field` for descending."""


class CredentialAgentReferenceModel(BaseModel):
    """The agent a sighting was attributed to, as it was when recorded."""

    agent_id: UUID4
    name: str
    agent_type: str


class CredentialModel(BaseModel):
    """A harvested credential's metadata. Responses never include the raw secret."""

    credential_id: UUID4
    realm: str | None
    username: str | None
    secret_type: CredentialType
    status: CredentialStatus
    description: str
    tags: list[str]
    credential_data: dict[str, JsonValue]
    sighting_count: int
    datetime_first_seen: datetime
    datetime_last_seen: datetime
    datetime_updated: datetime


class CredentialSecretModel(BaseModel):
    """A credential's plaintext secret, returned only by the secret endpoint.

    `secret_hash` is the SHA-256 hash of the secret. Credentials that share it hold the
    same secret.
    """

    # The error for a malformed response would otherwise show the secret.
    model_config = ConfigDict(hide_input_in_errors=True)

    credential_id: UUID4
    realm: str | None
    username: str | None
    secret_type: CredentialType
    secret: str = Field(repr=False)
    secret_hash: str
    secret_length: int


class CredentialSightingModel(BaseModel):
    """One recorded source a credential was observed from."""

    sighting_id: UUID4
    credential_id: UUID4
    agent: CredentialAgentReferenceModel | None
    # Opaque references the service stores verbatim; it does not require UUID version 4,
    # so these must accept any version or a stored non-v4 id would break this read.
    task_id: UUID | None
    artifact_id: UUID | None
    host: str | None
    origin: str
    datetime_first_seen: datetime
    datetime_last_seen: datetime


class CredentialIngestResultModel(BaseModel):
    """The outcome of ingesting a single credential."""

    credential: CredentialModel
    created: bool


class CredentialBulkIngestResultModel(BaseModel):
    """The outcome of ingesting a batch of credentials."""

    created_count: int
    merged_count: int
    credentials: list[CredentialModel]
