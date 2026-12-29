"""Domain objects for harvested credentials and their provenance sightings.

Live credentials are immutable snapshots the credentials service returns. Raw secret
strings are kept out of `Credential` entirely: callers that need the plaintext ask for a
`CredentialSecret` explicitly, and it redacts the secret from its `repr` so a traceback
never prints a stolen secret.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import JsonValue
from pydantic_core import to_jsonable_python

from consortium.api.models.enums import CredentialStatus, CredentialType

# The framework owns the limits on a credential's identifying metadata so the database
# schema can size its columns from them rather than the other way around (see
# docs/agents/layers-and-errors.md).
CREDENTIAL_REALM_MAX_LENGTH = 255
CREDENTIAL_USERNAME_MAX_LENGTH = 255
CREDENTIAL_HOST_MAX_LENGTH = 255
CREDENTIAL_ORIGIN_MAX_LENGTH = 128
CREDENTIAL_TAG_MAX_LENGTH = 64


@dataclass(frozen=True, slots=True)
class CredentialAgentReference:
    """A point-in-time snapshot of the agent a sighting was attributed to.

    Recorded when a sighting supplies an `agent_id`, so the attribution survives even
    after the agent's handler or capabilities change.
    """

    agent_id: uuid.UUID
    name: str
    agent_type: str

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the reference to a JSON-compatible dictionary."""
        return {
            "agent_id": str(self.agent_id),
            "name": self.name,
            "agent_type": self.agent_type,
        }


@dataclass(frozen=True, slots=True)
class Credential:
    """An immutable, secret-free snapshot of a harvested credential.

    Never carries the raw secret: only its `secret_hash` (used both as the deduplication
    key and to correlate the same secret seen across accounts) and its `secret_length`.
    A weak secret can be guessed from these two, so `to_json` leaves them out. Request the
    plaintext explicitly as a `CredentialSecret`.
    """

    credential_id: uuid.UUID
    realm: str | None
    username: str | None
    secret_type: CredentialType
    secret_hash: str
    secret_length: int
    status: CredentialStatus
    description: str
    tags: tuple[str, ...]
    credential_data: dict[str, JsonValue]
    sighting_count: int
    datetime_first_seen: datetime
    datetime_last_seen: datetime
    datetime_updated: datetime

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the credential to a JSON-compatible dictionary.

        Leaves out `secret_hash` and `secret_length`, as events carry this to users who
        are not allowed to reveal the secret.
        """
        return {
            "credential_id": str(self.credential_id),
            "realm": self.realm,
            "username": self.username,
            "secret_type": str(self.secret_type),
            "status": str(self.status),
            "description": self.description,
            "tags": list(self.tags),
            "credential_data": to_jsonable_python(self.credential_data),
            "sighting_count": self.sighting_count,
            "datetime_first_seen": to_jsonable_python(self.datetime_first_seen),
            "datetime_last_seen": to_jsonable_python(self.datetime_last_seen),
            "datetime_updated": to_jsonable_python(self.datetime_updated),
        }


@dataclass(frozen=True, slots=True)
class CredentialSecret:
    """The plaintext secret of a credential, fetched only on explicit request.

    `repr` redacts the secret so it never reaches a log line or a traceback dump.
    """

    credential_id: uuid.UUID
    realm: str | None
    username: str | None
    secret_type: CredentialType
    secret: str = field(repr=False)
    secret_hash: str
    secret_length: int

    def __repr__(self) -> str:
        return (
            f"CredentialSecret(credential_id={self.credential_id!r}, "
            f"realm={self.realm!r}, username={self.username!r}, "
            f"secret_type={self.secret_type!r}, "
            f"secret=<redacted {len(self.secret)} chars>)"
        )


@dataclass(frozen=True, slots=True)
class CredentialSighting:
    """A record of where and when a credential was observed."""

    sighting_id: uuid.UUID
    credential_id: uuid.UUID
    agent: CredentialAgentReference | None
    task_id: uuid.UUID | None
    artifact_id: uuid.UUID | None
    host: str | None
    origin: str
    datetime_first_seen: datetime
    datetime_last_seen: datetime

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the sighting to a JSON-compatible dictionary."""
        return {
            "sighting_id": str(self.sighting_id),
            "credential_id": str(self.credential_id),
            "agent": self.agent.to_json() if self.agent is not None else None,
            "task_id": str(self.task_id) if self.task_id is not None else None,
            "artifact_id": (
                str(self.artifact_id) if self.artifact_id is not None else None
            ),
            "host": self.host,
            "origin": self.origin,
            "datetime_first_seen": to_jsonable_python(self.datetime_first_seen),
            "datetime_last_seen": to_jsonable_python(self.datetime_last_seen),
        }


@dataclass(frozen=True, slots=True)
class CredentialInput:
    """One credential to ingest in a `create_many` batch.

    `repr` redacts the secret so a batch printed in a traceback never leaks secrets.
    """

    secret: str = field(repr=False)
    secret_type: CredentialType
    username: str | None = None
    realm: str | None = None
    status: CredentialStatus = CredentialStatus.UNVERIFIED
    description: str = ""
    tags: Sequence[str] = ()
    credential_data: Mapping[str, JsonValue] | None = None
    agent_id: str | uuid.UUID | None = None
    task_id: str | uuid.UUID | None = None
    artifact_id: str | uuid.UUID | None = None
    host: str | None = None
    origin: str = ""

    def __repr__(self) -> str:
        return (
            f"CredentialInput(secret=<redacted {len(self.secret)} chars>, "
            f"secret_type={self.secret_type!r}, username={self.username!r}, "
            f"realm={self.realm!r}, status={self.status!r}, "
            f"description={self.description!r}, tags={self.tags!r}, "
            f"credential_data={self.credential_data!r}, agent_id={self.agent_id!r}, "
            f"task_id={self.task_id!r}, artifact_id={self.artifact_id!r}, "
            f"host={self.host!r}, origin={self.origin!r})"
        )


@dataclass(frozen=True, slots=True)
class CredentialCreateResult:
    """The outcome of ingesting a single credential."""

    credential: Credential
    # True when a new record was inserted, False when merged into an existing one.
    created: bool


@dataclass(frozen=True, slots=True)
class CredentialBulkCreateResult:
    """The outcome of ingesting a batch of credentials."""

    created_count: int
    merged_count: int
    # The unique credentials the batch affected, in deterministic order.
    credentials: tuple[Credential, ...]
