from pydantic import UUID4, BaseModel, Field

from consortium.api.models.enums import UserPermissions
from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH


class PasswordUpdateRequestDataModel(BaseModel):
    """Current and replacement passwords for a change to the caller's own account."""

    old_password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)


class UpdateOwnUserAccountRequestDataModel(BaseModel):
    """Changes to the caller's username or password. Omitted fields stay unchanged."""

    username: str | None = None
    password: PasswordUpdateRequestDataModel | None = Field(default=None, repr=False)


class UpdateUserAccountByUserAccountIDRequestDataModel(BaseModel):
    """Account changes by ID. The `password` field takes the replacement password alone."""

    username: str | None = None
    password: str | None = Field(
        default=None, repr=False, max_length=MAX_PASSWORD_LENGTH
    )
    role_id: UUID4 | None = None


class UpdateRoleByRoleIDRequestDataModel(BaseModel):
    """Partial update to a role.

    Supplying `permissions` replaces the entire list. An empty list removes all
    permissions and omitting the field preserves them.
    """

    name: str | None = None
    description: str | None = None
    permissions: list[UserPermissions] | None = None
