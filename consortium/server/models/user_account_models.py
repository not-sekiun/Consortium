from pydantic import UUID4, BaseModel, Field

from consortium.server.models.role_models import RoleReferenceModel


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


# Used by assets to store persistent references on disk to the user account that
# uploaded them. `username` is the persistent identifier for a user account, and `role`
# records the name of the account's role at the moment the asset was uploaded.
class PersistentUserAccountReferenceModel(BaseModel):
    username: str
    role: str
