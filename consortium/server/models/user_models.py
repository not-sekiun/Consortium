from datetime import datetime

from pydantic import UUID4, BaseModel, Field

from consortium.server.models.role_models import RoleReferenceModel


class UserAccountReferenceModel(BaseModel):
    user_account_id: UUID4
    username: str


class UserModel(BaseModel):
    user_id: UUID4 = Field(examples=["string"])
    username: str
    display_name: str
    role: RoleReferenceModel
    user_account: UserAccountReferenceModel | None = None
    datetime_connected: datetime = Field(examples=["string"])
    datetime_last_active: datetime = Field(examples=["string"])


class JSONWebTokenModel(BaseModel):
    access_token: str
    token_type: str
