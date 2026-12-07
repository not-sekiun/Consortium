import uuid

from pydantic import UUID4, BaseModel, Field

from consortium.server.objects.user_account_objects import UserPermissions


class RoleReferenceModel(BaseModel):
    role_id: UUID4
    name: str
    description: str


class RoleModel(BaseModel):
    role_id: UUID4 = Field(default_factory=uuid.uuid4)
    name: str
    description: str
    permissions: list[UserPermissions]

    def to_reference(self) -> RoleReferenceModel:
        return RoleReferenceModel(
            role_id=self.role_id,
            name=self.name,
            description=self.description,
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.role_id})"
