from consortium.api.models.enums import UserPermissions

# Written out by hand because the names overlap: "AGENT" is also in the names of the
# generator and template permissions. `ALL` belongs to no domain, so no group grants it.
_DOMAINS: dict[str, frozenset[UserPermissions]] = {
    "user-accounts": frozenset(
        {
            UserPermissions.LOGOUT_USER_ACCOUNT,
            UserPermissions.CREATE_USER_ACCOUNT,
            UserPermissions.READ_USER_ACCOUNT,
            UserPermissions.READ_ALL_USER_ACCOUNTS,
            UserPermissions.READ_OWN_USER_ACCOUNT,
            UserPermissions.UPDATE_OWN_USER_ACCOUNT,
            UserPermissions.UPDATE_USER_ACCOUNT,
            UserPermissions.DELETE_USER_ACCOUNT,
        }
    ),
    "roles": frozenset(
        {
            UserPermissions.CREATE_ROLE,
            UserPermissions.READ_ALL_ROLES,
            UserPermissions.READ_ROLE,
            UserPermissions.UPDATE_ROLE,
            UserPermissions.DELETE_ROLE,
        }
    ),
    "users": frozenset(
        {
            UserPermissions.LOGOUT_USER,
            UserPermissions.READ_OWN_USER,
            UserPermissions.READ_ALL_USERS,
            UserPermissions.READ_USER,
            UserPermissions.UPDATE_OWN_USER,
            UserPermissions.UPDATE_USER,
        }
    ),
    "server": frozenset(
        {
            UserPermissions.READ_SERVER_RELEASE,
            UserPermissions.READ_SERVER_CONFIG,
        }
    ),
    "listeners": frozenset(
        {
            UserPermissions.CREATE_LISTENER,
            UserPermissions.READ_ALL_LISTENER_TEMPLATES,
            UserPermissions.READ_LISTENER_TEMPLATE,
            UserPermissions.READ_ALL_LISTENERS,
            UserPermissions.READ_LISTENER,
            UserPermissions.START_LISTENER,
            UserPermissions.STOP_LISTENER,
            UserPermissions.CANCEL_LISTENER,
            UserPermissions.UPDATE_LISTENER,
            UserPermissions.DELETE_LISTENER,
        }
    ),
    "agent-generators": frozenset(
        {
            UserPermissions.CREATE_AGENT_GENERATOR,
            UserPermissions.READ_ALL_AGENT_TEMPLATES,
            UserPermissions.READ_AGENT_TEMPLATE,
            UserPermissions.READ_ALL_AGENT_GENERATORS,
            UserPermissions.READ_AGENT_GENERATOR,
            UserPermissions.START_AGENT_GENERATOR,
            UserPermissions.STOP_AGENT_GENERATOR,
            UserPermissions.CANCEL_AGENT_GENERATOR,
            UserPermissions.UPDATE_AGENT_GENERATOR,
            UserPermissions.DELETE_AGENT_GENERATOR,
        }
    ),
    "remote-providers": frozenset(
        {
            UserPermissions.READ_ALL_REMOTE_PROVIDERS,
            UserPermissions.READ_REMOTE_PROVIDER,
        }
    ),
    "agents": frozenset(
        {
            UserPermissions.READ_ALL_AGENTS,
            UserPermissions.READ_AGENT,
            UserPermissions.READ_ALL_TASKS,
            UserPermissions.READ_TASK,
            UserPermissions.TASK_AGENT,
            UserPermissions.UPDATE_AGENT,
            UserPermissions.DELETE_AGENT,
            UserPermissions.CANCEL_TASK,
            UserPermissions.DELETE_TASK,
        }
    ),
    "events": frozenset({UserPermissions.USE_EVENTS_WEBSOCKET}),
    "channels": frozenset({UserPermissions.USE_CHANNELS_WEBSOCKET}),
    "assets": frozenset(
        {
            UserPermissions.UPLOAD_ASSET,
            UserPermissions.DOWNLOAD_ASSET,
            UserPermissions.READ_ALL_ASSETS,
            UserPermissions.READ_ASSET,
            UserPermissions.UPDATE_ASSET,
            UserPermissions.DELETE_ASSET,
        }
    ),
    "artifacts": frozenset(
        {
            UserPermissions.DOWNLOAD_ARTIFACT,
            UserPermissions.READ_ALL_ARTIFACTS,
            UserPermissions.READ_ARTIFACT,
            UserPermissions.UPDATE_ARTIFACT,
            UserPermissions.DELETE_ARTIFACT,
        }
    ),
    "payloads": frozenset(
        {
            UserPermissions.DOWNLOAD_PAYLOAD,
            UserPermissions.READ_ALL_PAYLOADS,
            UserPermissions.READ_PAYLOAD,
            UserPermissions.UPDATE_PAYLOAD,
            UserPermissions.DELETE_PAYLOAD,
        }
    ),
    "credentials": frozenset(
        {
            UserPermissions.CREATE_CREDENTIAL,
            UserPermissions.READ_ALL_CREDENTIALS,
            UserPermissions.READ_CREDENTIAL,
            UserPermissions.REVEAL_CREDENTIAL_SECRET,
            UserPermissions.UPDATE_CREDENTIAL,
            UserPermissions.DELETE_CREDENTIAL,
        }
    ),
    "stages": frozenset(
        {
            UserPermissions.CREATE_STAGE,
            UserPermissions.READ_ALL_STAGES,
            UserPermissions.READ_STAGE,
            UserPermissions.UPDATE_STAGE,
            UserPermissions.DELETE_STAGE,
        }
    ),
    "encryption": frozenset(
        {
            UserPermissions.READ_ENCRYPTION_KEY,
            UserPermissions.READ_ENCRYPTION_PROFILE,
        }
    ),
}


# The action is the first word of a permission's name.
def _group_by_action(
    permissions: frozenset[UserPermissions],
) -> dict[str, frozenset[UserPermissions]]:
    actions = sorted({permission.split("_")[0].lower() for permission in permissions})
    return {
        action: frozenset(
            permission
            for permission in permissions
            if permission.startswith(f"{action.upper()}_")
        )
        for action in actions
    }


_ACTIONS = _group_by_action(
    permissions=frozenset[UserPermissions]().union(*_DOMAINS.values())
)

PERMISSION_GROUPS: dict[str, frozenset[UserPermissions]] = {
    **_DOMAINS,
    **_ACTIONS,
    **{
        f"{domain}:{action}": permissions
        for domain, domain_permissions in _DOMAINS.items()
        for action, permissions in _group_by_action(
            permissions=domain_permissions
        ).items()
    },
}
"""The permissions each group stands for.

A group is a domain such as `listeners`, an action such as `read`, or both, such as
`listeners:read`.
"""


def expand_permissions(names: list[str]) -> list[UserPermissions]:
    """Replaces each group in a list of permission and group names by its permissions.

    The server accepts only permission names, so expand groups before creating or
    updating a role.

    Args:
        names: `UserPermissions` values and `PERMISSION_GROUPS` names, in any mix.

    Returns:
        The permissions, sorted and without duplicates.

    Raises:
        ValueError: If a name is neither a permission nor a group.
    """
    unknown = [
        name
        for name in names
        if name not in UserPermissions and name not in PERMISSION_GROUPS
    ]
    if unknown:
        raise ValueError(
            f"Unknown permission(s): {', '.join(unknown)}. "
            f"Available domains: {', '.join(_DOMAINS)}. "
            f"Available actions: {', '.join(_ACTIONS)}. "
            "Combine the two as domain:action. "
            f"Available permissions: {', '.join(UserPermissions)}."
        )
    permissions: set[UserPermissions] = set()
    for name in names:
        if name in UserPermissions:
            permissions.add(UserPermissions(name))
        else:
            permissions |= PERMISSION_GROUPS[name]
    return sorted(permissions)
