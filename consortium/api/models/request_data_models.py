from pydantic import UUID4, BaseModel, Field

from consortium.api.models.enums import UserPermissions
from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH


class PasswordUpdateRequestDataModel(BaseModel):
    old_password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)


class UpdateOwnUserAccountRequestDataModel(BaseModel):
    username: str | None = None
    password: PasswordUpdateRequestDataModel | None = Field(default=None, repr=False)


class UpdateUserAccountByUserAccountIDRequestDataModel(BaseModel):
    username: str | None = None
    password: str | None = Field(
        default=None, repr=False, max_length=MAX_PASSWORD_LENGTH
    )
    role_id: UUID4 | None = None


class UpdateRoleByRoleIDRequestDataModel(BaseModel):
    name: str | None = None
    description: str | None = None
    permissions: list[UserPermissions] | None = None
