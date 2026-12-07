import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Dialect, ForeignKey, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from consortium.server.models.role_models import RoleModel, RoleReferenceModel
from consortium.server.models.user_account_models import UserAccountModel
from consortium.server.objects.user_account_objects import UserPermissions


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
    __abstract__ = True

    resource_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    description: Mapped[str]
    datetime_created: Mapped[datetime]
    is_directory: Mapped[bool]


class AssetDBModel(RepositoryResourceDBModel):
    __tablename__ = "assets"

    user_account_username: Mapped[str]
    user_account_role: Mapped[str]


class ArtifactDBModel(RepositoryResourceDBModel):
    __tablename__ = "artifacts"

    agent_id: Mapped[uuid.UUID]
    agent_name: Mapped[str]
    agent_type: Mapped[str]


class PayloadDBModel(RepositoryResourceDBModel):
    __tablename__ = "payloads"

    agent_template_label: Mapped[str]
    agent_template_name: Mapped[str]
    build_parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    payload_data: Mapped[dict[str, Any]] = mapped_column(JSON)


PLUGIN_STORE_IDENTIFIER_MAX_LENGTH = 255


class PluginStoreEntryDBModel(Base):
    """A single JSON value in the shared plugin store.

    Entries are addressed by (namespace, collection, key). The namespace is owned by
    exactly one plugin, so plugins are isolated from each other.
    """

    __tablename__ = "plugin_store_entries"

    namespace: Mapped[str] = mapped_column(
        String(PLUGIN_STORE_IDENTIFIER_MAX_LENGTH), primary_key=True
    )
    collection: Mapped[str] = mapped_column(
        String(PLUGIN_STORE_IDENTIFIER_MAX_LENGTH), primary_key=True
    )
    key: Mapped[str] = mapped_column(
        String(PLUGIN_STORE_IDENTIFIER_MAX_LENGTH), primary_key=True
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

    def to_domain_model(self) -> RoleModel:
        return RoleModel(
            role_id=self.role_id,
            name=self.name,
            description=self.description,
            permissions=[UserPermissions(value) for value in self.permissions],
        )

    def to_reference_model(self) -> RoleReferenceModel:
        return RoleReferenceModel(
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
    password: Mapped[str]
    # RESTRICT: a role cannot be deleted while any account still holds it.
    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(RoleDBModel.role_id, ondelete="RESTRICT")
    )
    role: Mapped[RoleDBModel] = relationship(lazy="joined")

    def to_domain_model(self) -> UserAccountModel:
        return UserAccountModel(
            user_account_id=self.user_account_id,
            username=self.username,
            password=self.password,
            role=self.role.to_reference_model(),
        )
