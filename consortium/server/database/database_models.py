import copy
import uuid
from datetime import UTC, datetime
from typing import Any, Self

from sqlalchemy import (
    JSON,
    DateTime,
    Dialect,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from consortium.api.models.enums import (
    CredentialStatus,
    CredentialType,
    EncryptionKeyAlgorithm,
    EncryptionKeyKind,
    EventLogEntryType,
    StageSourceType,
    TaskState,
    UserPermissions,
)
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
)
from consortium.framework.crypto import PipelineSpecModel
from consortium.framework.objects.credential_objects import (
    CREDENTIAL_HOST_MAX_LENGTH,
    CREDENTIAL_ORIGIN_MAX_LENGTH,
    CREDENTIAL_REALM_MAX_LENGTH,
    CREDENTIAL_USERNAME_MAX_LENGTH,
    Credential,
    CredentialAgentReference,
    CredentialSecret,
    CredentialSighting,
)
from consortium.framework.objects.encryption_objects import (
    ENCRYPTION_NAME_MAX_LENGTH,
    EncryptionKey,
    EncryptionKeySecret,
    EncryptionProfile,
    EncryptionTlsCertificateInfo,
)
from consortium.framework.objects.role_objects import Role, RoleReference
from consortium.framework.objects.task_objects import Task, TaskErrorRecord
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import RepositoryResourceRecord
from consortium.server.objects.stage_objects import StageRecord


class UTCDateTime(TypeDecorator[datetime]):
    # SQLite stores no offset and returns naive values, so store every instant as UTC
    # and mark values read back as UTC. Naive input has no defined instant: reject it.
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Database datetimes must be timezone-aware.")
        return value.astimezone(UTC)

    def process_result_value(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None or value.tzinfo is not None:
            return value
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime}


class RepositoryResourceDBModel(Base):
    """Persisted metadata for a single resource stored in a repository directory.

    The resource's bytes remain on disk under the repository directory keyed by
    `resource_id`; SQL is authoritative for its metadata only.
    """

    __tablename__ = "repository_resources"

    # Stored as the member's value ("assets"), not its name, in a VARCHAR sized to the
    # longest value. A string that is not a member is rejected before it is sent.
    repository: Mapped[RepositoryName] = mapped_column(
        Enum(
            RepositoryName,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        ),
        primary_key=True,
    )
    resource_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    description: Mapped[str]
    datetime_created: Mapped[datetime]
    is_directory: Mapped[bool]
    data: Mapped[dict[str, Any]] = mapped_column(JSON)

    @classmethod
    def from_record(
        cls, repository: RepositoryName, record: RepositoryResourceRecord
    ) -> Self:
        """Builds the row that stores `record` in `repository`."""
        return cls(
            repository=repository,
            resource_id=record.resource_id,
            name=record.name,
            description=record.description,
            # Normalized so the record read back from the new row is in UTC too; a
            # naive value is left for `UTCDateTime` to reject.
            datetime_created=(
                record.datetime_created.astimezone(UTC)
                if record.datetime_created.tzinfo is not None
                else record.datetime_created
            ),
            is_directory=record.is_directory,
            data=copy.deepcopy(record.data),
        )

    def to_record(self) -> RepositoryResourceRecord:
        """Returns a detached copy of this row's metadata."""
        return RepositoryResourceRecord(
            resource_id=self.resource_id,
            name=self.name,
            description=self.description,
            datetime_created=self.datetime_created,
            is_directory=self.is_directory,
            data=copy.deepcopy(self.data),
        )


EXTENSION_STORE_IDENTIFIER_MAX_LENGTH = 255


class ExtensionStoreEntryDBModel(Base):
    """A single JSON value in the shared extension store.

    Entries are addressed by (namespace, collection, key). The namespace is owned by
    exactly one extension, so extensions are isolated from each other.
    """

    __tablename__ = "extension_store_entries"

    namespace: Mapped[str] = mapped_column(
        String(EXTENSION_STORE_IDENTIFIER_MAX_LENGTH), primary_key=True
    )
    collection: Mapped[str] = mapped_column(
        String(EXTENSION_STORE_IDENTIFIER_MAX_LENGTH), primary_key=True
    )
    key: Mapped[str] = mapped_column(
        String(EXTENSION_STORE_IDENTIFIER_MAX_LENGTH), primary_key=True
    )
    # `none_as_null=False` persists a Python `None` as JSON `null` rather than SQL
    # NULL so a stored `None` is distinguishable from a missing entry.
    value: Mapped[Any] = mapped_column(JSON(none_as_null=False))
    datetime_updated: Mapped[datetime]


class RoleDBModel(Base):
    __tablename__ = "roles"

    role_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(unique=True)
    description: Mapped[str]
    # Permission values, as stored by the UserPermissions members that granted them.
    permissions: Mapped[list[str]] = mapped_column(JSON)

    def to_domain_model(self) -> Role:
        return Role(
            role_id=self.role_id,
            name=self.name,
            description=self.description,
            permissions=tuple(UserPermissions(value) for value in self.permissions),
        )

    def to_domain_reference(self) -> RoleReference:
        return RoleReference(
            role_id=self.role_id,
            name=self.name,
            description=self.description,
        )


class UserAccountDBModel(Base):
    __tablename__ = "user_accounts"

    user_account_id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    # RESTRICT: a role cannot be deleted while any account still holds it.
    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(RoleDBModel.role_id, ondelete="RESTRICT")
    )
    role: Mapped[RoleDBModel] = relationship(lazy="joined")

    def to_domain_model(self) -> UserAccount:
        return UserAccount(
            user_account_id=self.user_account_id,
            username=self.username,
            password_hash=self.password_hash,
            role=self.role.to_domain_reference(),
        )


class TaskErrorJSON(TypeDecorator[TaskErrorRecord]):
    """Stores a `TaskErrorRecord` as a nullable JSON object (`SQL NULL` for None)."""

    impl = JSON(none_as_null=True)
    cache_ok = True

    def result_processor(self, dialect: Dialect, coltype: Any):
        super_proc = super().result_processor(dialect, coltype)

        def _process(value: Any) -> Any:
            try:
                return super_proc(value) if super_proc is not None else value
            except SQLAlchemyError:
                raise
            except Exception as exc:
                raise SQLAlchemyError(
                    "Stored task error JSON could not be decoded."
                ) from exc

        return _process

    def process_bind_param(
        self, value: TaskErrorRecord | None, dialect: Dialect
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        return value.to_json()

    def process_result_value(
        self, value: dict[str, Any] | None, dialect: Dialect
    ) -> TaskErrorRecord | None:
        if value is None:
            return None
        try:
            if not isinstance(value, dict):
                raise TypeError(
                    f"Expected JSON object for task error, got {type(value).__name__}."
                )
            code = value["code"]
            message = value["message"]
            if not isinstance(code, str) or not isinstance(message, str):
                raise TypeError("Task error 'code' and 'message' must be strings.")
            detail = value.get("detail")
            if detail is not None and not isinstance(detail, dict):
                raise TypeError(
                    "Expected JSON object or null for task error detail, "
                    f"got {type(detail).__name__}."
                )
            return TaskErrorRecord(
                code=code,
                message=message,
                detail=copy.deepcopy(detail) if detail is not None else None,
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise SQLAlchemyError(
                "Stored task error JSON does not match the expected schema."
            ) from exc


class CurrentProgressJSON(TypeDecorator[CurrentProgress]):
    """Stores a `CurrentProgress` snapshot as a nullable JSON object (`SQL NULL` for None)."""

    impl = JSON(none_as_null=True)
    cache_ok = True

    def result_processor(self, dialect: Dialect, coltype: Any):
        super_proc = super().result_processor(dialect, coltype)

        def _process(value: Any) -> Any:
            try:
                return super_proc(value) if super_proc is not None else value
            except SQLAlchemyError:
                raise
            except Exception as exc:
                raise SQLAlchemyError(
                    "Stored task progress JSON could not be decoded."
                ) from exc

        return _process

    def process_bind_param(
        self, value: CurrentProgress | None, dialect: Dialect
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        if value.datetime_reported.tzinfo is None:
            raise ValueError("Progress datetimes must be timezone-aware.")
        return {
            "percent_complete": value.percent_complete,
            "message": value.message,
            "data": copy.deepcopy(value.data),
            "datetime_reported": value.datetime_reported.astimezone(UTC).isoformat(),
        }

    def process_result_value(
        self, value: dict[str, Any] | None, dialect: Dialect
    ) -> CurrentProgress | None:
        if value is None:
            return None
        try:
            if not isinstance(value, dict):
                raise TypeError(
                    "Expected JSON object for task progress, "
                    f"got {type(value).__name__}."
                )
            raw_reported = value["datetime_reported"]
            if not isinstance(raw_reported, str):
                raise TypeError("Task progress 'datetime_reported' must be a string.")
            reported = datetime.fromisoformat(raw_reported)
            if reported.tzinfo is None:
                reported = reported.replace(tzinfo=UTC)
            else:
                reported = reported.astimezone(UTC)
            percent_complete = value["percent_complete"]
            if isinstance(percent_complete, bool) or not isinstance(
                percent_complete, (int, float)
            ):
                raise TypeError("Task progress 'percent_complete' must be a number.")
            message = value["message"]
            if message is not None and not isinstance(message, str):
                raise TypeError("Task progress 'message' must be a string or null.")
            data = value["data"]
            if not isinstance(data, dict):
                raise TypeError(
                    "Expected JSON object for task progress data, "
                    f"got {type(data).__name__}."
                )
            return CurrentProgress(
                percent_complete=percent_complete,
                message=message,
                data=copy.deepcopy(data),
                datetime_reported=reported,
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise SQLAlchemyError(
                "Stored task progress JSON does not match the expected schema."
            ) from exc


class TaskDBModel(Base):
    """Persisted record for an agent task and its event-log header state.

    `last_sequence` starts at -1 so `total_count` is `last_sequence + 1` and every
    entry append can increment `last_sequence` under the parent row lock without
    scanning `task_event_log_entries`.

    `datetime_started` is set atomically when transitioning `QUEUED -> RUNNING` and
    never modified afterward, so for any pending task `datetime_started is None`
    identifies `QUEUED` and `datetime_started is not None` identifies `RUNNING`.
    """

    __tablename__ = "tasks"

    task_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    # Agents are not persisted in SQL, so `agent_id` is indexed without a foreign key.
    agent_id: Mapped[uuid.UUID] = mapped_column(index=True)
    command: Mapped[str]
    arguments: Mapped[dict[str, Any]] = mapped_column(JSON)
    channels: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[TaskState] = mapped_column(
        Enum(
            TaskState,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        ),
        index=True,
    )
    error: Mapped[TaskErrorRecord | None] = mapped_column(TaskErrorJSON, nullable=True)
    current_progress: Mapped[CurrentProgress | None] = mapped_column(
        CurrentProgressJSON, nullable=True
    )
    last_sequence: Mapped[int] = mapped_column(default=-1, server_default=text("-1"))
    datetime_created: Mapped[datetime]
    datetime_started: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    datetime_completed: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )

    def to_domain_model(self) -> Task:
        """Returns a detached immutable snapshot of this task row."""
        return Task(
            task_id=self.task_id,
            agent_id=self.agent_id,
            command=self.command,
            arguments=copy.deepcopy(self.arguments),
            channels=copy.deepcopy(self.channels),
            state=self.state,
            error=copy.deepcopy(self.error),
            current_progress=copy.deepcopy(self.current_progress),
            total_count=self.last_sequence + 1,
            datetime_created=self.datetime_created,
            datetime_started=self.datetime_started,
            datetime_completed=self.datetime_completed,
        )


class TaskEventLogEntryDBModel(Base):
    """A single persisted event log entry belonging to a task."""

    __tablename__ = "task_event_log_entries"

    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(TaskDBModel.task_id, ondelete="CASCADE"),
        primary_key=True,
    )
    sequence: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[EventLogEntryType] = mapped_column(
        Enum(
            EventLogEntryType,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    message: Mapped[str | None] = mapped_column(nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    datetime_reported: Mapped[datetime]

    def to_event_log_entry(self) -> EventLogEntry:
        """Returns a detached snapshot of this event log entry."""
        return EventLogEntry(
            sequence=self.sequence,
            event_type=self.event_type,
            message=self.message,
            data=copy.deepcopy(self.data),
            datetime_reported=self.datetime_reported,
        )


# A UUID in its canonical string form is 36 characters. The companion `*_key` columns
# store `""` for an absent value so uniqueness works identically on SQLite and
# PostgreSQL, which both treat `NULL` as distinct from every other `NULL`.
_UUID_KEY_LENGTH = 36


class CredentialDBModel(Base):
    """A single deduplicated harvested credential and its metadata.

    A credential's identity is `(realm_key, username_key, secret_type, secret_hash)`.
    The nullable `realm`/`username` columns carry the real values for display, while the
    non-null `realm_key`/`username_key` companions (`""` when absent) back the unique
    constraint so deduplication behaves the same on every backend.
    """

    __tablename__ = "credentials"

    credential_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    realm: Mapped[str | None] = mapped_column(
        String(CREDENTIAL_REALM_MAX_LENGTH), nullable=True
    )
    realm_key: Mapped[str] = mapped_column(String(CREDENTIAL_REALM_MAX_LENGTH))
    username: Mapped[str | None] = mapped_column(
        String(CREDENTIAL_USERNAME_MAX_LENGTH), nullable=True
    )
    username_key: Mapped[str] = mapped_column(String(CREDENTIAL_USERNAME_MAX_LENGTH))
    secret_type: Mapped[CredentialType] = mapped_column(
        Enum(
            CredentialType,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    secret_hash: Mapped[str] = mapped_column(String(64))
    # Loaded only on request, so that reading metadata never fetches a secret.
    secret: Mapped[str] = mapped_column(Text, deferred=True)
    secret_length: Mapped[int] = mapped_column(Integer)
    status: Mapped[CredentialStatus] = mapped_column(
        Enum(
            CredentialStatus,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    description: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(JSON)
    credential_data: Mapped[dict[str, Any]] = mapped_column(JSON)
    sighting_count: Mapped[int] = mapped_column(Integer, default=0)
    datetime_first_seen: Mapped[datetime]
    datetime_last_seen: Mapped[datetime]
    datetime_updated: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint(
            "realm_key",
            "username_key",
            "secret_type",
            "secret_hash",
            name="uq_credentials_identity",
        ),
        Index("ix_credentials_realm_username", "realm_key", "username_key"),
        Index("ix_credentials_secret_type", "secret_type"),
        Index("ix_credentials_status", "status"),
        Index("ix_credentials_secret_hash", "secret_hash"),
        Index("ix_credentials_first_seen", "datetime_first_seen"),
    )

    def to_domain_model(self) -> Credential:
        """Returns a detached, secret-free snapshot of this credential."""
        return Credential(
            credential_id=self.credential_id,
            realm=self.realm,
            username=self.username,
            secret_type=self.secret_type,
            secret_hash=self.secret_hash,
            secret_length=self.secret_length,
            status=self.status,
            description=self.description,
            tags=tuple(self.tags),
            credential_data=copy.deepcopy(self.credential_data),
            sighting_count=self.sighting_count,
            datetime_first_seen=self.datetime_first_seen,
            datetime_last_seen=self.datetime_last_seen,
            datetime_updated=self.datetime_updated,
        )

    def to_secret(self) -> CredentialSecret:
        """Returns the detached plaintext secret bundle of this credential."""
        return CredentialSecret(
            credential_id=self.credential_id,
            realm=self.realm,
            username=self.username,
            secret_type=self.secret_type,
            secret=self.secret,
            secret_hash=self.secret_hash,
            secret_length=self.secret_length,
        )


class CredentialSightingDBModel(Base):
    """A record of one source a credential was observed from.

    A sighting's source is `(credential_id, agent_id, task_id, artifact_id, host,
    origin)`. As with the credential identity, the non-null `*_key` companions (`""` when
    absent) back the unique constraint. `agent_id`, `task_id` and `artifact_id` are
    indexed but carry no foreign key, so deleting the referenced agent, task or artifact
    never touches the sighting.
    """

    __tablename__ = "credential_sightings"

    sighting_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    credential_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(CredentialDBModel.credential_id, ondelete="CASCADE"),
        index=True,
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    agent: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    host: Mapped[str | None] = mapped_column(
        String(CREDENTIAL_HOST_MAX_LENGTH), nullable=True
    )
    origin: Mapped[str] = mapped_column(String(CREDENTIAL_ORIGIN_MAX_LENGTH))
    agent_id_key: Mapped[str] = mapped_column(String(_UUID_KEY_LENGTH))
    task_id_key: Mapped[str] = mapped_column(String(_UUID_KEY_LENGTH))
    artifact_id_key: Mapped[str] = mapped_column(String(_UUID_KEY_LENGTH))
    host_key: Mapped[str] = mapped_column(String(CREDENTIAL_HOST_MAX_LENGTH))
    datetime_first_seen: Mapped[datetime]
    datetime_last_seen: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint(
            "credential_id",
            "agent_id_key",
            "task_id_key",
            "artifact_id_key",
            "host_key",
            "origin",
            name="uq_credential_sightings_source",
        ),
    )

    def to_domain_model(self) -> CredentialSighting:
        """Returns a detached snapshot of this sighting."""
        agent = None
        if self.agent is not None:
            agent = CredentialAgentReference(
                agent_id=uuid.UUID(self.agent["agent_id"]),
                name=self.agent["name"],
                agent_type=self.agent["agent_type"],
            )
        return CredentialSighting(
            sighting_id=self.sighting_id,
            credential_id=self.credential_id,
            agent=agent,
            task_id=self.task_id,
            artifact_id=self.artifact_id,
            host=self.host,
            origin=self.origin,
            datetime_first_seen=self.datetime_first_seen,
            datetime_last_seen=self.datetime_last_seen,
        )


def _certificate_info_from_json(
    value: dict[str, Any] | None,
) -> EncryptionTlsCertificateInfo | None:
    # Reconstructs the parsed certificate details stored by `EncryptionTlsCertificateInfo.to_json()`.
    if value is None:
        return None
    not_valid_before = datetime.fromisoformat(value["not_valid_before"])
    not_valid_after = datetime.fromisoformat(value["not_valid_after"])
    return EncryptionTlsCertificateInfo(
        subject=value["subject"],
        issuer=value["issuer"],
        san_dns_names=tuple(value["san_dns_names"]),
        san_ip_addresses=tuple(value["san_ip_addresses"]),
        not_valid_before=not_valid_before.astimezone(UTC),
        not_valid_after=not_valid_after.astimezone(UTC),
        fingerprint_sha256=value["fingerprint_sha256"],
        is_ca=value["is_ca"],
    )


class EncryptionKeyDBModel(Base):
    """A managed encryption key, keypair or TLS certificate and its secret material.

    `secret_material` holds the symmetric key, the raw or PKCS#8 PEM private key, or the
    PKCS#8 PEM private key of a certificate. It is never part of the metadata object the
    database detaches by default.
    """

    __tablename__ = "encryption_keys"

    key_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(
        String(ENCRYPTION_NAME_MAX_LENGTH), unique=True, index=True
    )
    description: Mapped[str]
    kind: Mapped[EncryptionKeyKind] = mapped_column(
        Enum(
            EncryptionKeyKind,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    algorithm: Mapped[EncryptionKeyAlgorithm] = mapped_column(
        Enum(
            EncryptionKeyAlgorithm,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    secret_material: Mapped[bytes] = mapped_column(LargeBinary)
    public_material: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # SET NULL: deleting a CA leaves any leaf it signed, now without a managed issuer.
    issuer_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("encryption_keys.key_id", ondelete="SET NULL"), nullable=True
    )
    certificate_info: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    key_data: Mapped[dict[str, Any]] = mapped_column(JSON)
    datetime_created: Mapped[datetime]
    datetime_updated: Mapped[datetime]

    def to_domain_model(self) -> EncryptionKey:
        """Returns a detached metadata snapshot, without secret material."""
        return EncryptionKey(
            key_id=self.key_id,
            name=self.name,
            description=self.description,
            kind=self.kind,
            algorithm=self.algorithm,
            public_material=self.public_material,
            issuer_key_id=self.issuer_key_id,
            certificate_info=_certificate_info_from_json(self.certificate_info),
            key_data=copy.deepcopy(self.key_data),
            datetime_created=self.datetime_created,
            datetime_updated=self.datetime_updated,
        )

    def to_secret(self) -> EncryptionKeySecret:
        """Returns a detached bundle of this key's secret material."""
        return EncryptionKeySecret(
            key_id=self.key_id,
            name=self.name,
            kind=self.kind,
            algorithm=self.algorithm,
            secret_bytes=self.secret_material,
            public_material=self.public_material,
        )


class EncryptionProfileDBModel(Base):
    """A named transform-pipeline recipe bound to managed keys by canonical key ID."""

    __tablename__ = "encryption_profiles"

    profile_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(
        String(ENCRYPTION_NAME_MAX_LENGTH), unique=True, index=True
    )
    description: Mapped[str]
    spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    profile_data: Mapped[dict[str, Any]] = mapped_column(JSON)
    datetime_created: Mapped[datetime]
    datetime_updated: Mapped[datetime]

    def to_domain_model(self) -> EncryptionProfile:
        """Returns a detached snapshot of this profile."""
        spec = PipelineSpecModel.model_validate(self.spec)
        key_ids = tuple(
            sorted({uuid.UUID(key_ref) for key_ref in spec.referenced_key_refs()})
        )
        return EncryptionProfile(
            profile_id=self.profile_id,
            name=self.name,
            description=self.description,
            spec=spec,
            key_ids=key_ids,
            profile_data=copy.deepcopy(self.profile_data),
            datetime_created=self.datetime_created,
            datetime_updated=self.datetime_updated,
        )


class EncryptionProfileKeyDBModel(Base):
    """A key a profile references, so a key cannot be deleted while a profile uses it.

    `ON DELETE RESTRICT` on `key_id` blocks deleting a referenced key even under a race
    with a concurrent profile write; `ON DELETE CASCADE` on `profile_id` clears these
    rows when the profile is deleted.
    """

    __tablename__ = "encryption_profile_keys"

    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("encryption_profiles.profile_id", ondelete="CASCADE"),
        primary_key=True,
    )
    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("encryption_keys.key_id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    )


class StageDBModel(Base):
    """A hosted stage, backed by a payload or an asset."""

    __tablename__ = "stages"

    stage_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_type: Mapped[StageSourceType] = mapped_column(
        Enum(
            StageSourceType,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    # No foreign key: a stage whose resource was deleted is still listed.
    resource_id: Mapped[uuid.UUID]
    key: Mapped[str | None] = mapped_column(nullable=True, unique=True)
    name: Mapped[str]
    description: Mapped[str]
    # ID strings, or SQL NULL for any listener. Listeners are not in the database.
    allowed_listener_ids: Mapped[list[str] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    max_downloads: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool]
    download_count: Mapped[int] = mapped_column(Integer)
    reset_generation: Mapped[int] = mapped_column(Integer)
    stage_data: Mapped[dict[str, Any]] = mapped_column(JSON)
    datetime_created: Mapped[datetime]
    datetime_last_served: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )

    @classmethod
    def from_record(cls, record: StageRecord) -> Self:
        """Builds the row that stores `record`."""
        return cls(
            stage_id=record.stage_id,
            source_type=record.source_type,
            resource_id=record.resource_id,
            key=record.key,
            name=record.name,
            description=record.description,
            allowed_listener_ids=(
                None
                if record.allowed_listener_ids is None
                else sorted(str(value) for value in record.allowed_listener_ids)
            ),
            max_downloads=record.max_downloads,
            enabled=record.enabled,
            download_count=record.download_count,
            reset_generation=record.reset_generation,
            stage_data=copy.deepcopy(record.stage_data),
            datetime_created=record.datetime_created,
            datetime_last_served=record.datetime_last_served,
        )

    def to_record(self) -> StageRecord:
        """Returns a detached copy of this row."""
        return StageRecord(
            stage_id=self.stage_id,
            source_type=self.source_type,
            resource_id=self.resource_id,
            key=self.key,
            name=self.name,
            description=self.description,
            allowed_listener_ids=(
                None
                if self.allowed_listener_ids is None
                else frozenset(uuid.UUID(value) for value in self.allowed_listener_ids)
            ),
            max_downloads=self.max_downloads,
            enabled=self.enabled,
            download_count=self.download_count,
            reset_generation=self.reset_generation,
            stage_data=copy.deepcopy(self.stage_data),
            datetime_created=self.datetime_created,
            datetime_last_served=self.datetime_last_served,
        )
