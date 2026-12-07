from pydantic import UUID4, BaseModel, Field

from consortium.server.objects.user_account_objects import UserPermissions


class PasswordUpdateRequestDataModel(BaseModel):
    old_password: str = Field(repr=False)
    new_password: str = Field(repr=False)


class UpdateOwnUserAccountRequestDataModel(BaseModel):
    username: str | None = None
    password: PasswordUpdateRequestDataModel | None = Field(default=None, repr=False)


class UpdateUserAccountByUserAccountIDRequestDataModel(BaseModel):
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    role_id: UUID4 | None = None


class UpdateRoleByRoleIDRequestDataModel(BaseModel):
    name: str | None = None
    description: str | None = None
    permissions: list[UserPermissions] | None = None
