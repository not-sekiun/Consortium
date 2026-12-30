import uuid
from collections.abc import Collection

from sqlalchemy import bindparam, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.api.models.user_account_models import UserAccountSort
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.server.database.database_models import RoleDBModel, UserAccountDBModel
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseReferenceNotFoundError,
)
from consortium.server.utils.uuid_utils import parse_uuid, uuid_prefix_bounds


async def _require_role(session: AsyncSession, role_id: str | uuid.UUID) -> uuid.UUID:
    # Write sessions acquire SQLite's write lock up front via BEGIN IMMEDIATE, while
    # FOR KEY SHARE locks the role row on PostgreSQL. A concurrent delete of the role
    # therefore waits for this transaction, then fails on the foreign key, so a role
    # deleted after this check cannot surface as a constraint violation here.
    parsed_role_id = parse_uuid(value=role_id)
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


class UserAccountsDatabase(BaseDatabase):
    async def create(
        self,
        username: str,
        password_hash: str,
        role_id: str | uuid.UUID,
    ) -> UserAccount:
        async with self._session(
            action="create the user account", write=True
        ) as session:
            account = UserAccountDBModel(
                username=username,
                password_hash=password_hash,
                role_id=await _require_role(session=session, role_id=role_id),
            )
            session.add(account)
            await session.flush()
            await session.refresh(account, attribute_names=["role"])
            return account.to_domain_model()

    async def get_all(
        self,
        role_id: uuid.UUID | None = None,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: UserAccountSort = "username",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[UserAccount]:
        statement = select(UserAccountDBModel)
        if role_id is not None:
            statement = statement.where(UserAccountDBModel.role_id == role_id)
        if ids is not None:
            if not ids:
                return []
            # Written into the statement: there is no maximum, and both databases
            # limit the number of bound parameters.
            statement = statement.where(
                UserAccountDBModel.user_account_id.in_(
                    bindparam(
                        key="ids",
                        value=list(ids),
                        expanding=True,
                        literal_execute=True,
                    )
                )
            )
        if id_prefix is not None:
            bounds = uuid_prefix_bounds(prefix=id_prefix)
            if bounds is None:
                return []
            statement = statement.where(
                UserAccountDBModel.user_account_id.between(*bounds)
            )
        if search is not None:
            # No stored text holds a NUL on PostgreSQL, and SQLite would search for
            # only what comes before it.
            if "\x00" in search:
                return []
            statement = statement.where(
                UserAccountDBModel.username.icontains(search, autoescape=True)
            )
        sort_column = {"username": func.lower(UserAccountDBModel.username)}[
            sort.removeprefix("-")
        ]
        order = (sort_column, UserAccountDBModel.user_account_id)
        if sort.startswith("-"):
            order = tuple(column.desc() for column in order)
        statement = statement.order_by(*order).limit(limit).offset(offset)

        async with self._session(action="get all user accounts") as session:
            result = await session.scalars(statement)
            return [row.to_domain_model() for row in result.all()]

    async def find(
        self,
        user_account_id: str | uuid.UUID,
    ) -> UserAccount | None:
        user_account_id = parse_uuid(value=user_account_id)
        if user_account_id is None:
            return None

        async with self._session(action="get the user account by ID") as session:
            result = await session.get(UserAccountDBModel, user_account_id)
            return result.to_domain_model() if result else None

    async def find_by_username(self, username: str) -> UserAccount | None:
        async with self._session(action="get the user account by username") as session:
            result = (
                await session.scalars(
                    select(UserAccountDBModel).where(
                        UserAccountDBModel.username == username
                    )
                )
            ).one_or_none()
            return result.to_domain_model() if result else None

    async def update(
        self,
        user_account_id: str | uuid.UUID,
        username: str | None = None,
        password_hash: str | None = None,
        role_id: str | uuid.UUID | None = None,
    ) -> UserAccount | None:
        user_account_id = parse_uuid(value=user_account_id)
        if user_account_id is None:
            return None

        try:
            async with self._session(
                action="update the user account", write=True
            ) as session:
                # Restrict FOR UPDATE to `user_accounts`: `role` is eagerly joined
                # via LEFT OUTER JOIN, and PostgreSQL rejects unqualified FOR UPDATE
                # on the nullable side of an outer join.
                account = await session.get(
                    UserAccountDBModel,
                    user_account_id,
                    with_for_update={"of": UserAccountDBModel},
                )
                if account is None:
                    return None
                if username is not None:
                    account.username = username
                if password_hash is not None:
                    account.password_hash = password_hash
                if role_id is not None:
                    account.role_id = await _require_role(
                        session=session, role_id=role_id
                    )
                await session.flush()
                await session.refresh(account, attribute_names=["role"])
                return account.to_domain_model()
        except StaleDataError:
            return None

    async def delete(
        self,
        user_account_id: str | uuid.UUID,
    ) -> bool:
        user_account_id = parse_uuid(value=user_account_id)
        if user_account_id is None:
            return False

        async with self._session(
            action="delete the user account", write=True
        ) as session:
            result = await session.execute(
                delete(UserAccountDBModel).where(
                    UserAccountDBModel.user_account_id == user_account_id
                )
            )
            return bool(result.rowcount)
