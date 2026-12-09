from pydantic import UUID4, BaseModel

from consortium.api.models.enums import UserPermissions


class RoleReferenceModel(BaseModel):
    role_id: UUID4
    name: str
    description: str


class RoleModel(BaseModel):
    role_id: UUID4
    name: str
    description: str
    permissions: list[UserPermissions]
