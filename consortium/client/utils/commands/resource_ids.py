# Lists show the start of each ID, so commands take that too and work with the whole ID.

import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from consortium.api.rest import RestAPI
from consortium.client.ui.messages import print_error

_MINIMUM_PREFIX_LENGTH = 4
# What the server accepts as the start of an ID.
_PREFIX_PATTERN = re.compile(r"[0-9a-fA-F][0-9a-fA-F-]{0,35}")


def _is_whole_id(text: str) -> bool:
    try:
        uuid.UUID(text)
    except ValueError:
        return False
    return True


# Whether `resolve_id` can take the text, for arguments that are a name or an ID.
def is_id_or_prefix(text: str) -> bool:
    return _is_whole_id(text) or (
        len(text) >= _MINIMUM_PREFIX_LENGTH
        and _PREFIX_PATTERN.fullmatch(text) is not None
    )


# Returns None once the reason was printed. A whole ID is not looked up, as reading one
# thing takes less permission than listing them.
async def resolve_id(
    typed_id: str,
    list_method: Callable[..., Awaitable[list[Any]]],
    id_field: str,
    kind: str,
) -> str | None:
    if _is_whole_id(typed_id):
        # In the usual form, as client sessions are looked up by that text.
        return str(uuid.UUID(typed_id))
    if _PREFIX_PATTERN.fullmatch(typed_id) is None:
        print_error(f"'{typed_id}' is not the start of any {kind} ID.")
        return None
    if len(typed_id) < _MINIMUM_PREFIX_LENGTH:
        print_error(
            f"'{typed_id}' is too short. Give at least {_MINIMUM_PREFIX_LENGTH} "
            f"characters of the {kind} ID."
        )
        return None

    # Two are enough to tell that the text is ambiguous.
    matches = await list_method(id_prefix=typed_id, limit=2)
    if not matches:
        print_error(f"No {kind} has an ID starting with '{typed_id}'.")
        return None
    if len(matches) > 1:
        print_error(
            f"More than one {kind} has an ID starting with '{typed_id}'. Give more "
            "characters."
        )
        return None
    return str(getattr(matches[0], id_field))


async def resolve_agent_id(rest_api: RestAPI, typed_id: str) -> str | None:
    return await resolve_id(
        typed_id=typed_id,
        list_method=rest_api.get_all_agents,
        id_field="agent_id",
        kind="agent",
    )


async def resolve_listener_id(rest_api: RestAPI, typed_id: str) -> str | None:
    return await resolve_id(
        typed_id=typed_id,
        list_method=rest_api.get_all_listeners,
        id_field="listener_id",
        kind="listener",
    )


async def resolve_agent_generator_id(rest_api: RestAPI, typed_id: str) -> str | None:
    return await resolve_id(
        typed_id=typed_id,
        list_method=rest_api.get_all_agent_generators,
        id_field="agent_generator_id",
        kind="agent generator",
    )
