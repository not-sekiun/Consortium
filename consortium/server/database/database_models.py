import copy
import uuid
from datetime import UTC, datetime
from typing import Any, Self

from sqlalchemy import JSON, DateTime, Dialect, Enum, ForeignKey, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from consortium.api.models.enums import UserPermissions
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import RepositoryResourceRecord
from consortium.server.objects.role_objects import Role, RoleReference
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
