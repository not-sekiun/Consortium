import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from consortium.server.database.database_models import UserAccountDBModel
from consortium.server.models.user_account_models import UserAccountModel


class UserAccountsDatabase:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create_user_account(
        self,
        username: str,
        password: str,
        role: str,
    ) -> UserAccountModel:
        raise NotImplementedError

    async def get_all_user_accounts(self) -> list[UserAccountModel]:
        async with AsyncSession(self._engine) as session:
            result = await session.execute(select(UserAccountDBModel))
            return [row.to_domain_model() for row in result.scalars().all()]

    async def get_user_account_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> UserAccountModel:
        raise NotImplementedError

    async def get_user_account_by_username(self, username: str) -> UserAccountModel:
        raise NotImplementedError

    async def update_user_account_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
        username: str | None = None,
        password: str | None = None,
        role: str | None = None,
    ) -> UserAccountModel:
        raise NotImplementedError

    async def delete_user_account_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> None:
        raise NotImplementedError
