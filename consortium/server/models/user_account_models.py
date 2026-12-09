from pydantic import BaseModel


# Used by assets to store persistent references on disk to the user account that
# uploaded them. `username` is the persistent identifier for a user account, and `role`
# records the name of the account's role at the moment the asset was uploaded.
class PersistentUserAccountReferenceModel(BaseModel):
    username: str
    role: str
