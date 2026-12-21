import copy
import uuid
from datetime import UTC, datetime
from typing import Any, Self

from sqlalchemy import JSON, DateTime, Dialect, Enum, ForeignKey, String, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from consortium.api.models.enums import (
    EventLogEntryType,
    TaskState,
    UserPermissions,
)
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import RepositoryResourceRecord
from consortium.server.objects.role_objects import Role, RoleReference
from consortium.server.objects.task_objects import Task, TaskErrorRecord
from consortium.server.objects.user_account_objects import UserAccount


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
            state=self.state,
            error=(
                TaskErrorRecord(
                    code=self.error.code,
                    message=self.error.message,
                    detail=copy.deepcopy(self.error.detail)
                    if self.error.detail is not None
                    else None,
                )
                if self.error is not None
                else None
            ),
            current_progress=(
                CurrentProgress(
                    percent_complete=self.current_progress.percent_complete,
                    message=self.current_progress.message,
                    data=copy.deepcopy(self.current_progress.data),
                    datetime_reported=self.current_progress.datetime_reported,
                )
                if self.current_progress is not None
                else None
            ),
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
