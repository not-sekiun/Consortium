from pydantic import UUID4, BaseModel, Field

from consortium.api.models.role_models import RoleReferenceModel


class UserAccountModel(BaseModel):
    user_account_id: UUID4
    username: str
    # The account endpoints return the password on purpose: admins can read account
    # passwords. A future password hash must never be returned or logged. repr=False
    # keeps it out of any log line that reprs this model.
    password: str = Field(repr=False)
    role: RoleReferenceModel


class LiveUserAccountReferenceModel(BaseModel):
    user_account_id: UUID4
    username: str
    role: RoleReferenceModel
