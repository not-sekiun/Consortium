import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from consortium.server.models.user_account_models import UserAccountModel


class Base(DeclarativeBase):
    pass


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


class UserAccountDBModel(Base):
    __tablename__ = "user_accounts"

    user_account_id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )
    username: Mapped[str] = mapped_column(unique=True)
    password: Mapped[str]
    role: Mapped[str]

    def to_domain_model(self) -> UserAccountModel:
        return UserAccountModel(
            user_account_id=self.user_account_id,
            username=self.username,
            password=self.password,
            role=self.role,
        )

    @classmethod
    def from_domain_model(cls, model: UserAccountModel) -> UserAccountDBModel:
        return cls(
            user_account_id=model.user_account_id,
            username=model.username,
            password=model.password,
            role=model.role,
        )
