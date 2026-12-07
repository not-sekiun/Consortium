import uuid
from contextlib import AbstractAsyncContextManager

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import RoleDBModel, UserAccountDBModel
from consortium.server.database.sessions import read_only_session, transaction_session
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseReferenceNotFoundError,
)
from consortium.server.models.user_account_models import UserAccountModel


def _parse_uuid(value: str | uuid.UUID) -> uuid.UUID | None:
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return value


async def _require_role(session: AsyncSession, role_id: str | uuid.UUID) -> uuid.UUID:
    # FOR KEY SHARE (ignored by SQLite, which serializes writers) makes a concurrent
    # delete of the role wait for this transaction, then fail on the foreign key, so a
    # role deleted after this check cannot surface as a constraint violation here.
    parsed_role_id = _parse_uuid(value=role_id)
    role = (
        None
        if parsed_role_id is None
        else await session.get(
            RoleDBModel,
            parsed_role_id,
            with_for_update={"read": True, "key_share": True},
        )
    )
    if role is None:
        raise DatabaseReferenceNotFoundError(message=f"No role has the ID '{role_id}'.")
    return role.role_id


class UserAccountsDatabase:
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

    async def create_user_account(
        self,
        username: str,
        password: str,
        role_id: str | uuid.UUID,
    ) -> UserAccountModel:
        async with self._transaction_session(
            action="create the user account"
        ) as session:
            account = UserAccountDBModel(
                username=username,
                password=password,
                role_id=await _require_role(session=session, role_id=role_id),
            )
            session.add(account)
            await session.flush()
            await session.refresh(account, attribute_names=["role"])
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
        role_id: str | uuid.UUID | None = None,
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
                if role_id is not None:
                    account.role_id = await _require_role(
                        session=session, role_id=role_id
                    )
                await session.flush()
                await session.refresh(account, attribute_names=["role"])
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
