from typing import Literal

from pydantic import UUID4, BaseModel

from consortium.api.models.role_models import RoleReferenceModel

# The longest password the account endpoints accept. Argon2 pre-hashes long input, so
# this mainly bounds request bodies.
MAX_PASSWORD_LENGTH = 1024

# Printable ASCII, without a space at either end. Two usernames that look the same are
# then the same.
USERNAME_PATTERN = r"[!-~]([ -~]*[!-~])?"


UserAccountSort = Literal["username", "-username"]
"""The order of a list of user accounts: a field, or `-field` for descending."""


class UserAccountModel(BaseModel):
    """Stored account with its username and role. Responses omit credentials."""

    user_account_id: UUID4
    username: str
    role: RoleReferenceModel


class LiveUserAccountReferenceModel(BaseModel):
    """Current username and role of the account referenced by an asset."""

    user_account_id: UUID4
    username: str
    role: RoleReferenceModel
