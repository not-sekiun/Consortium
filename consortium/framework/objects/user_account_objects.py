import uuid
from dataclasses import dataclass, field

from consortium.framework.objects.role_objects import RoleReference


# The API layer of the server maps this to the wire `UserAccountModel`. Credential
# handling belongs here and in the database, not on the wire model. Only an Argon2id hash
# of the password is ever stored; the plaintext never reaches this object or the database.
@dataclass(frozen=True, slots=True)
class UserAccount:
    """A user account and the role it has."""

    user_account_id: uuid.UUID
    username: str
    # repr=False keeps the hash out of repr(), which neutralises every {!r} log site
    # that dumps an account or a User wrapping one.
    password_hash: str = field(repr=False)
    role: RoleReference

    def __str__(self) -> str:
        return f"'{self.username}' ({self.user_account_id})"
