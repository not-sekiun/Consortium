import uuid
from dataclasses import dataclass, field

from consortium.server.objects.role_objects import RoleReference


# The server's own record of a user account. The database returns it, the services, the
# CLI and `User` work with it, and the API layer maps it to the wire
# `UserAccountModel` (see consortium/server/api/mappers.py). Credential handling, such
# as a future move to password hashes, belongs here and in the database, not on the
# wire model.
@dataclass(frozen=True, slots=True)
class UserAccount:
    user_account_id: uuid.UUID
    username: str
    # repr=False keeps the password out of repr(), which neutralises every {!r} log site
    # that dumps an account or a User wrapping one.
    password: str = field(repr=False)
    role: RoleReference

    def __str__(self) -> str:
        return f"'{self.username}' ({self.user_account_id})"
