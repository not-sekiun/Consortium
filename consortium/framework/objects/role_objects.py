import uuid
from dataclasses import dataclass

from consortium.api.models.enums import UserPermissions

# The API layer of the server maps these to the wire models in
# consortium.api.models.role_models.


@dataclass(frozen=True, slots=True)
class RoleReference:
    """A role without its permissions, as an account or a session carries it."""

    role_id: uuid.UUID
    name: str
    description: str

    def to_json(self) -> dict[str, str]:
        """Serializes the role reference to a JSON-compatible dictionary."""
        return {
            "role_id": str(self.role_id),
            "name": self.name,
            "description": self.description,
        }

    def __str__(self) -> str:
        return f"'{self.name}' ({self.role_id})"


@dataclass(frozen=True, slots=True)
class Role:
    """A role and the permissions it grants."""

    role_id: uuid.UUID
    name: str
    description: str
    permissions: tuple[UserPermissions, ...]

    def to_reference(self) -> RoleReference:
        """Returns the role without its permissions."""
        return RoleReference(
            role_id=self.role_id, name=self.name, description=self.description
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.role_id})"
