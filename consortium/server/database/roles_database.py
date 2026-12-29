import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm.exc import StaleDataError

from consortium.api.models.enums import UserPermissions
from consortium.framework.objects.role_objects import Role
from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.sessions import BaseDatabase


class RolesDatabase(BaseDatabase):
    async def get_all(self) -> list[Role]:
        async with self._session(action="get all roles") as session:
            result = await session.scalars(
                select(RoleDBModel).order_by(RoleDBModel.name)
            )
            return [row.to_domain_model() for row in result.all()]

    async def find(self, role_id: uuid.UUID) -> Role | None:
        async with self._session(action="get the role by ID") as session:
            result = await session.get(RoleDBModel, role_id)
            return result.to_domain_model() if result else None

    async def create(
        self, name: str, description: str, permissions: list[UserPermissions]
    ) -> Role:
        async with self._session(action="create the role", write=True) as session:
            role = RoleDBModel(
                name=name,
                description=description,
                permissions=[str(permission) for permission in permissions],
            )
            session.add(role)
            await session.flush()
            return role.to_domain_model()

    async def update(
        self,
        role_id: uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        permissions: list[UserPermissions] | None = None,
    ) -> Role | None:
        try:
            async with self._session(action="update the role", write=True) as session:
                role = await session.get(RoleDBModel, role_id, with_for_update=True)
                if role is None:
                    return None
                if name is not None:
                    role.name = name
                if description is not None:
                    role.description = description
                if permissions is not None:
                    role.permissions = [str(permission) for permission in permissions]
                await session.flush()
                return role.to_domain_model()
        except StaleDataError:
            return None

    async def delete(self, role_id: uuid.UUID) -> bool:
        async with self._session(action="delete the role", write=True) as session:
            result = await session.execute(
                delete(RoleDBModel).where(RoleDBModel.role_id == role_id)
            )
            return bool(result.rowcount)
