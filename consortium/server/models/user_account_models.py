import uuid

from pydantic import UUID4, BaseModel, Field

from consortium.server.models.role_models import RoleReferenceModel


class UserAccountModel(BaseModel):
    user_account_id: UUID4 = Field(default_factory=uuid.uuid4)
    username: str
    # repr=False keeps the plaintext password out of repr(), which neutralises every
    # {!r} log site that dumps an account or a User wrapping one. The account endpoints
    # return this model, password included, on purpose: admins can read account
    # passwords. A future password hash must never be returned or logged.
    password: str = Field(repr=False)
    role: RoleReferenceModel

    def __str__(self) -> str:
        return f"'{self.username}' ({self.user_account_id})"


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
