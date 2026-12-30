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
        UserPermissions.READ_USER,
        UserPermissions.UPDATE_OWN_USER,
        UserPermissions.READ_SERVER_RELEASE,
        UserPermissions.READ_SERVER_CONFIG,
        UserPermissions.READ_ALL_LISTENER_TEMPLATES,
        UserPermissions.READ_LISTENER_TEMPLATE,
        UserPermissions.READ_ALL_LISTENERS,
        UserPermissions.READ_LISTENER,
        UserPermissions.READ_ALL_AGENT_TEMPLATES,
        UserPermissions.READ_AGENT_TEMPLATE,
        UserPermissions.READ_ALL_AGENT_GENERATORS,
        UserPermissions.READ_AGENT_GENERATOR,
        UserPermissions.READ_ALL_REMOTE_PROVIDERS,
        UserPermissions.READ_REMOTE_PROVIDER,
        UserPermissions.READ_ALL_AGENTS,
        UserPermissions.READ_AGENT,
        UserPermissions.READ_ALL_TASKS,
        UserPermissions.READ_TASK,
        UserPermissions.USE_EVENTS_WEBSOCKET,
        UserPermissions.READ_ALL_ASSETS,
        UserPermissions.READ_ASSET,
        UserPermissions.READ_ALL_ARTIFACTS,
        UserPermissions.READ_ARTIFACT,
        UserPermissions.READ_ALL_PAYLOADS,
        UserPermissions.READ_PAYLOAD,
        UserPermissions.READ_ALL_CREDENTIALS,
        UserPermissions.READ_CREDENTIAL,
        UserPermissions.READ_ALL_STAGES,
        UserPermissions.READ_STAGE,
        UserPermissions.READ_ENCRYPTION_KEY,
        UserPermissions.READ_ENCRYPTION_PROFILE,
    }
)
_OPERATOR_PERMISSIONS = _SPECTATOR_PERMISSIONS | frozenset(
    {
        UserPermissions.UPDATE_OWN_USER_ACCOUNT,
        UserPermissions.CREATE_LISTENER,
        UserPermissions.START_LISTENER,
        UserPermissions.STOP_LISTENER,
        UserPermissions.CANCEL_LISTENER,
        UserPermissions.UPDATE_LISTENER,
        UserPermissions.DELETE_LISTENER,
        UserPermissions.CREATE_AGENT_GENERATOR,
        UserPermissions.START_AGENT_GENERATOR,
        UserPermissions.STOP_AGENT_GENERATOR,
        UserPermissions.CANCEL_AGENT_GENERATOR,
        UserPermissions.UPDATE_AGENT_GENERATOR,
        UserPermissions.DELETE_AGENT_GENERATOR,
        UserPermissions.TASK_AGENT,
        UserPermissions.UPDATE_AGENT,
        UserPermissions.DELETE_AGENT,
        UserPermissions.CANCEL_TASK,
        UserPermissions.DELETE_TASK,
        UserPermissions.USE_CHANNELS_WEBSOCKET,
        UserPermissions.UPLOAD_ASSET,
        UserPermissions.DOWNLOAD_ASSET,
        UserPermissions.UPDATE_ASSET,
        UserPermissions.DELETE_ASSET,
        UserPermissions.DOWNLOAD_ARTIFACT,
        UserPermissions.UPDATE_ARTIFACT,
        UserPermissions.DELETE_ARTIFACT,
        UserPermissions.DOWNLOAD_PAYLOAD,
        UserPermissions.UPDATE_PAYLOAD,
        UserPermissions.DELETE_PAYLOAD,
        UserPermissions.CREATE_CREDENTIAL,
        UserPermissions.REVEAL_CREDENTIAL_SECRET,
        UserPermissions.UPDATE_CREDENTIAL,
        UserPermissions.DELETE_CREDENTIAL,
        UserPermissions.CREATE_STAGE,
        UserPermissions.UPDATE_STAGE,
        UserPermissions.DELETE_STAGE,
    }
)

# Seeded once, when a database is first created. After that they are ordinary roles that
# can be renamed, edited or deleted, and are never recreated.
DEFAULT_ROLES = (
    DefaultRole(
        name="ADMIN",
        description="Full access, including user accounts and roles.",
        permissions=frozenset({UserPermissions.ALL}),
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
