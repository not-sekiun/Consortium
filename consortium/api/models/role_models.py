from typing import Literal

from pydantic import UUID4, BaseModel

from consortium.api.models.enums import UserPermissions

RoleSort = Literal[
    "name",
    "-name",
]
"""The order of a list of roles: a field, or `-field` for descending."""


class RoleReferenceModel(BaseModel):
    """Role identity and description as embedded in a session or account."""

    role_id: UUID4
    name: str
    description: str


class RoleModel(BaseModel):
    """Role with the full set of permissions it grants."""

    role_id: UUID4
    name: str
    description: str
    permissions: list[UserPermissions]
