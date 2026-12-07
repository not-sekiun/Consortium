import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import UserAccountDBModel
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.models.user_account_models import UserAccountModel


def _parse_uuid(value: str | uuid.UUID) -> uuid.UUID | None:
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return value


class UserAccountsDatabase:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @asynccontextmanager
    async def _read_only_session(self, action: str) -> AsyncGenerator[AsyncSession]:
        try:
            async with self._session_factory() as session:
                yield session
        except SQLAlchemyError as exc:
            raise BaseDatabaseError(message=f"Failed to {action}.") from exc

    @asynccontextmanager
    async def _transaction_session(self, action: str) -> AsyncGenerator[AsyncSession]:
        try:
            async with self._session_factory.begin() as session:
                yield session
        except StaleDataError:
            raise
        except IntegrityError as exc:
            raise DatabaseIntegrityError(
                message=f"Failed to {action}. A database constraint was violated."
            ) from exc
        except SQLAlchemyError as exc:
            raise BaseDatabaseError(message=f"Failed to {action}.") from exc

    async def create_user_account(
        self,
        user_account_model: UserAccountModel,
    ) -> UserAccountModel:
        async with self._transaction_session(
            action="create the user account"
        ) as session:
            account = UserAccountDBModel.from_domain_model(model=user_account_model)
            session.add(account)
            await session.flush()
            return account.to_domain_model()

    async def get_all_user_accounts(self) -> list[UserAccountModel]:
        async with self._read_only_session(action="get all user accounts") as session:
            result = await session.scalars(select(UserAccountDBModel))
            return [row.to_domain_model() for row in result.all()]

    async def get_user_account_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> UserAccountModel | None:
        user_account_id = _parse_uuid(value=user_account_id)
        if user_account_id is None:
            return None

        async with self._read_only_session(
            action="get the user account by ID"
        ) as session:
            result = await session.get(UserAccountDBModel, user_account_id)
            return result.to_domain_model() if result else None

    async def get_user_account_by_username(
        self, username: str
    ) -> UserAccountModel | None:
        async with self._read_only_session(
            action="get the user account by username"
        ) as session:
            result = (
                await session.scalars(
                    select(UserAccountDBModel).where(
                        UserAccountDBModel.username == username
                    )
                )
            ).one_or_none()
            return result.to_domain_model() if result else None

    async def update_user_account_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
        username: str | None = None,
        password: str | None = None,
        role: str | None = None,
    ) -> UserAccountModel | None:
        user_account_id = _parse_uuid(value=user_account_id)
        if user_account_id is None:
            return None

        try:
            async with self._transaction_session(
                action="update the user account"
            ) as session:
                account = await session.get(UserAccountDBModel, user_account_id)
                if account is None:
                    return None
                if username is not None:
                    account.username = username
                if password is not None:
                    account.password = password
                if role is not None:
                    account.role = role
                await session.flush()
                return account.to_domain_model()
        except StaleDataError:
            return None

    async def delete_user_account_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> bool:
        user_account_id = _parse_uuid(value=user_account_id)
        if user_account_id is None:
            return False

        async with self._transaction_session(
            action="delete the user account"
        ) as session:
            result = await session.execute(
                delete(UserAccountDBModel).where(
                    UserAccountDBModel.user_account_id == user_account_id
                )
            )
            return bool(result.rowcount)
