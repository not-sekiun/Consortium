from pydantic import UUID4, BaseModel

from consortium.api.models.role_models import RoleReferenceModel

# The longest password the account endpoints accept. Argon2 pre-hashes long input, so
# this mainly bounds request bodies.
MAX_PASSWORD_LENGTH = 1024


class UserAccountModel(BaseModel):
    user_account_id: UUID4
    username: str
    role: RoleReferenceModel


class LiveUserAccountReferenceModel(BaseModel):
    user_account_id: UUID4
    username: str
    role: RoleReferenceModel
