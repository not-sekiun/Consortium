import uuid
from dataclasses import dataclass

from consortium.api.models.enums import UserPermissions


@dataclass(frozen=True)
class DefaultRole:
    name: str
    description: str
    permissions: frozenset[UserPermissions]


_SPECTATOR_PERMISSIONS = frozenset(
    {
        UserPermissions.READ_OWN_USER_ACCOUNT,
        UserPermissions.READ_OWN_USER,
        UserPermissions.READ_ALL_USERS,
        UserPermissions.READ_USER_BY_USER_ID,
        UserPermissions.UPDATE_OWN_USER,
        UserPermissions.READ_SERVER_RELEASE,
        UserPermissions.READ_SERVER_CONFIG,
        UserPermissions.READ_ALL_LISTENER_TEMPLATES,
        UserPermissions.READ_LISTENER_TEMPLATE_BY_LISTENER_TEMPLATE_ID,
        UserPermissions.READ_ALL_LISTENERS,
        UserPermissions.READ_LISTENER_BY_LISTENER_ID,
        UserPermissions.READ_ALL_AGENT_TEMPLATES,
        UserPermissions.READ_AGENT_TEMPLATE_BY_AGENT_TEMPLATE_ID,
        UserPermissions.READ_ALL_AGENT_GENERATORS,
        UserPermissions.READ_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID,
        UserPermissions.READ_ALL_REMOTE_PROVIDERS,
        UserPermissions.READ_REMOTE_PROVIDER_BY_PROVIDER_ID,
        UserPermissions.READ_ALL_AGENTS,
        UserPermissions.READ_AGENT_BY_AGENT_ID,
        UserPermissions.READ_ALL_AGENT_TASKS,
        UserPermissions.READ_AGENT_TASK_BY_TASK_ID,
        UserPermissions.USE_EVENTS_WEBSOCKET,
        UserPermissions.READ_ALL_ASSETS,
        UserPermissions.READ_ASSET_BY_ASSET_ID,
        UserPermissions.READ_ALL_ARTIFACTS,
        UserPermissions.READ_ARTIFACT_BY_ARTIFACT_ID,
        UserPermissions.READ_ALL_PAYLOADS,
        UserPermissions.READ_PAYLOAD_BY_PAYLOAD_ID,
    }
)
_OPERATOR_PERMISSIONS = _SPECTATOR_PERMISSIONS | frozenset(
    {
        UserPermissions.UPDATE_OWN_USER_ACCOUNT,
        UserPermissions.CREATE_LISTENER,
        UserPermissions.START_LISTENER_BY_LISTENER_ID,
        UserPermissions.STOP_LISTENER_BY_LISTENER_ID,
        UserPermissions.CANCEL_LISTENER_BY_LISTENER_ID,
        UserPermissions.UPDATE_LISTENER_BY_LISTENER_ID,
        UserPermissions.DELETE_LISTENER_BY_LISTENER_ID,
        UserPermissions.CREATE_AGENT_GENERATOR,
        UserPermissions.START_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID,
        UserPermissions.STOP_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID,
        UserPermissions.CANCEL_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID,
        UserPermissions.UPDATE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID,
        UserPermissions.DELETE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID,
        UserPermissions.TASK_AGENT_BY_AGENT_ID,
        UserPermissions.UPDATE_AGENT_BY_AGENT_ID,
        UserPermissions.DELETE_AGENT_BY_AGENT_ID,
        UserPermissions.CANCEL_AGENT_TASK_BY_TASK_ID,
        UserPermissions.DELETE_AGENT_TASK_BY_TASK_ID,
        UserPermissions.USE_CHANNELS_WEBSOCKET,
        UserPermissions.UPLOAD_ASSETS,
        UserPermissions.DOWNLOAD_ASSETS,
        UserPermissions.UPDATE_ASSET_BY_ASSET_ID,
        UserPermissions.DELETE_ASSET_BY_ASSET_ID,
        UserPermissions.DOWNLOAD_ARTIFACTS,
        UserPermissions.UPDATE_ARTIFACT_BY_ARTIFACT_ID,
        UserPermissions.DELETE_ARTIFACT_BY_ARTIFACT_ID,
        UserPermissions.DOWNLOAD_PAYLOADS,
        UserPermissions.UPDATE_PAYLOAD_BY_PAYLOAD_ID,
        UserPermissions.DELETE_PAYLOAD_BY_PAYLOAD_ID,
    }
)

# Seeded once, when a database is first created. After that they are ordinary roles that
# can be renamed, edited or deleted, and are never recreated.
DEFAULT_ROLES = (
    DefaultRole(
        name="ADMIN",
        description="Full access, including user accounts and roles.",
        permissions=frozenset(UserPermissions),
    ),
    DefaultRole(
        name="OPERATOR",
        description="Runs operations: listeners, agents, tasks and repositories.",
        permissions=_OPERATOR_PERMISSIONS,
    ),
    DefaultRole(
        name="SPECTATOR",
        description="Read-only access to operations.",
        permissions=_SPECTATOR_PERMISSIONS,
    ),
)


# The server's own records of roles. The database returns these, the services and the
# CLI work with them, and the API layer maps them to the wire models in
# consortium.api.models.role_models (see consortium/server/api/mappers.py).


@dataclass(frozen=True, slots=True)
class RoleReference:
    role_id: uuid.UUID
    name: str
    description: str

    def to_json(self) -> dict[str, str]:
        return {
            "role_id": str(self.role_id),
            "name": self.name,
            "description": self.description,
        }

    def __str__(self) -> str:
        return f"'{self.name}' ({self.role_id})"


@dataclass(frozen=True, slots=True)
class Role:
    role_id: uuid.UUID
    name: str
    description: str
    permissions: tuple[UserPermissions, ...]

    def to_reference(self) -> RoleReference:
        return RoleReference(
            role_id=self.role_id, name=self.name, description=self.description
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.role_id})"
