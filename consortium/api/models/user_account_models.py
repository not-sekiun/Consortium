from pydantic import UUID4, BaseModel

from consortium.api.models.role_models import RoleReferenceModel


class UserAccountModel(BaseModel):
    user_account_id: UUID4
    username: str
    role: RoleReferenceModel


class LiveUserAccountReferenceModel(BaseModel):
    user_account_id: UUID4
    username: str
    role: RoleReferenceModel
