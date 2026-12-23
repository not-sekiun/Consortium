from pydantic import BaseModel


# Used by assets to store persistent references on disk to the user account that
# uploaded them. `user_account_id` identifies the account and is the only field used to
# look it up: a username can be changed and then taken by another account. `username` and
# the role name in `role` record what was true at the moment the asset was uploaded.
class PersistentUserAccountReferenceModel(BaseModel):
    user_account_id: str
    username: str
    role: str
