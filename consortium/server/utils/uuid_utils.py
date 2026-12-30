import string
import uuid
from collections.abc import Collection


def normalize_uuid(value: str | uuid.UUID) -> str:
    return str(value)


def canonicalize_uuid(value: str | uuid.UUID) -> str | None:
    # Records keyed by a canonical lowercase UUID string need the lookup value put in
    # the same form before it is compared, so that an uppercase or braced id matches an
    # entry attached with a UUID object. Returns None when the value is not a UUID at
    # all, which callers treat as "no such record" rather than as an error. Kept
    # separate from normalize_uuid, which every service calls with identifiers that are
    # not always UUIDs and which must keep returning a str for error messages.
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def parse_uuid(value: str | uuid.UUID) -> uuid.UUID | None:
    canonical = canonicalize_uuid(value=value)
    if canonical is None:
        return None
    return uuid.UUID(canonical)


# The lowest and highest UUID that start with the prefix, or None when no UUID can. A
# prefix is matched as this range because SQLite and PostgreSQL store UUIDs differently.
def uuid_prefix_bounds(prefix: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    digits = prefix.replace("-", "")
    if len(digits) > 32 or not set(digits) <= set(string.hexdigits):
        return None
    return uuid.UUID(digits.ljust(32, "0")), uuid.UUID(digits.ljust(32, "f"))


# Values that are not UUIDs match nothing, so they are left out.
def parse_uuids(values: Collection[str | uuid.UUID]) -> list[uuid.UUID]:
    return [
        parsed for value in values if (parsed := parse_uuid(value=value)) is not None
    ]
