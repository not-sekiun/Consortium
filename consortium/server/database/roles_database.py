import uuid
from contextlib import AbstractAsyncContextManager

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.sessions import read_only_session, transaction_session
from consortium.server.models.role_models import RoleModel
from consortium.server.objects.user_account_objects import UserPermissions


class RolesDatabase:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def _read_only_session(
        self, action: str
    ) -> AbstractAsyncContextManager[AsyncSession]:
        return read_only_session(session_factory=self._session_factory, action=action)

    def _transaction_session(
        self, action: str
    ) -> AbstractAsyncContextManager[AsyncSession]:
        return transaction_session(session_factory=self._session_factory, action=action)

    async def get_all_roles(self) -> list[RoleModel]:
        async with self._read_only_session(action="get all roles") as session:
            result = await session.scalars(
                select(RoleDBModel).order_by(RoleDBModel.name)
            )
            return [row.to_domain_model() for row in result.all()]

    async def get_role_by_role_id(self, role_id: uuid.UUID) -> RoleModel | None:
        async with self._read_only_session(action="get the role by ID") as session:
            result = await session.get(RoleDBModel, role_id)
            return result.to_domain_model() if result else None

    async def create_role(
        self, name: str, description: str, permissions: list[UserPermissions]
    ) -> RoleModel:
        async with self._transaction_session(action="create the role") as session:
            role = RoleDBModel(
                name=name,
                description=description,
                permissions=[str(permission) for permission in permissions],
            )
            session.add(role)
            await session.flush()
            return role.to_domain_model()

    async def update_role_by_role_id(
        self,
        role_id: uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        permissions: list[UserPermissions] | None = None,
    ) -> RoleModel | None:
        try:
            async with self._transaction_session(action="update the role") as session:
                role = await session.get(RoleDBModel, role_id)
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

    async def delete_role_by_role_id(self, role_id: uuid.UUID) -> bool:
        async with self._transaction_session(action="delete the role") as session:
            result = await session.execute(
                delete(RoleDBModel).where(RoleDBModel.role_id == role_id)
            )
            return bool(result.rowcount)
