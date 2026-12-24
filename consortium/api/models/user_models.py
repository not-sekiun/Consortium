from datetime import datetime

from pydantic import UUID4, BaseModel, Field

from consortium.api.models.role_models import RoleReferenceModel


class UserAccountReferenceModel(BaseModel):
    """Identity of the account associated with a session."""

    user_account_id: UUID4
    username: str


class UserModel(BaseModel):
    """One live login session.

    Each session has its own `user_id` and `display_name`. Multiple sessions
    can share an account. `user_account` is `None` for a session without one.
    `datetime_last_active` is when the session last made an authenticated request
    or opened a websocket.
    """

    user_id: UUID4 = Field(examples=["string"])
    username: str
    display_name: str
    role: RoleReferenceModel
    user_account: UserAccountReferenceModel | None
    datetime_connected: datetime = Field(examples=["string"])
    datetime_last_active: datetime = Field(examples=["string"])


class JSONWebTokenModel(BaseModel):
    """Login response containing the access token and its `bearer` token type."""

    access_token: str
    token_type: str
