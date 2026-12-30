import uuid
from collections.abc import Collection

from sqlalchemy import delete, func, select
from sqlalchemy.orm.exc import StaleDataError

from consortium.api.models.enums import UserPermissions
from consortium.api.models.role_models import RoleSort
from consortium.framework.objects.role_objects import Role
from consortium.server.database.collection_queries import filter_sort_and_page
from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.sessions import BaseDatabase


class RolesDatabase(BaseDatabase):
    async def get_all(
        self,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: RoleSort = "name",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Role]:
        statement = filter_sort_and_page(
            statement=select(RoleDBModel),
            id_column=RoleDBModel.role_id,
            search_columns=[RoleDBModel.name, RoleDBModel.description],
            sort_columns={"name": func.lower(RoleDBModel.name)},
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        if statement is None:
            return []

        async with self._session(action="get all roles") as session:
            result = await session.scalars(statement)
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
