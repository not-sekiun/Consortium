from pydantic import BaseModel, Field


class PasswordUpdateRequestDataModel(BaseModel):
    old_password: str = Field(repr=False)
    new_password: str = Field(repr=False)


class UpdateOwnUserAccountRequestDataModel(BaseModel):
    username: str | None = None
    password: PasswordUpdateRequestDataModel | None = Field(default=None, repr=False)


class UpdateUserAccountByUserAccountIDRequestDataModel(BaseModel):
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    role: str | None = None
