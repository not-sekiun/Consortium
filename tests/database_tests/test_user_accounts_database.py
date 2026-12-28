import dataclasses
import uuid
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.engine import create_session_factory
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
    DatabaseReferenceNotFoundError,
)
from tests.database_helpers import create_in_memory_test_engine

_MISSING_UUID = uuid.UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = await create_in_memory_test_engine()
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def roles(engine: AsyncEngine) -> dict[str, RoleReference]:
    rows = [
        RoleDBModel(name=name, description=f"{name} role", permissions=[])
        for name in ("ADMIN", "OPERATOR", "SPECTATOR")
    ]
    async with create_session_factory(engine=engine).begin() as session:
        session.add_all(rows)
    return {row.name: row.to_domain_reference() for row in rows}


@pytest.fixture
def database(engine: AsyncEngine) -> UserAccountsDatabase:
    return UserAccountsDatabase(session_factory=create_session_factory(engine=engine))


@pytest.fixture
async def stored_account(
    database: UserAccountsDatabase, roles: dict[str, RoleReference]
) -> UserAccount:
    return await database.create_user_account(
        username="operator",
        password_hash="private-password",
        role_id=roles["OPERATOR"].role_id,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("as_string", [False, True])
async def test_create_user_account_persists_account_with_its_role(
    database: UserAccountsDatabase,
    roles: dict[str, RoleReference],
    as_string: bool,
):
    role_id = roles["OPERATOR"].role_id
    created = await database.create_user_account(
        username="operator",
        password_hash="private-password",
        role_id=str(role_id) if as_string else role_id,
    )

    assert (created.username, created.password_hash) == ("operator", "private-password")
    assert created.role == roles["OPERATOR"]
    assert (
        await database.get_user_account_by_user_account_id(
            user_account_id=created.user_account_id
        )
        == created
    )


@pytest.mark.anyio
async def test_create_user_account_rejects_duplicate_username(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
):
    with pytest.raises(DatabaseIntegrityError) as error:
        await database.create_user_account(
            username=stored_account.username,
            password_hash="another-password",
            role_id=roles["SPECTATOR"].role_id,
        )

    assert isinstance(error.value.__cause__, IntegrityError)
    assert error.value.code == "DATABASE_INTEGRITY_ERROR"
    assert error.value.message == (
        "Failed to create the user account. A database constraint was violated."
    )
    assert "another-password" not in str(error.value)
    assert error.value.detail is None
    assert await database.get_all_user_accounts() == [stored_account]


@pytest.mark.anyio
@pytest.mark.parametrize("role_id", [_MISSING_UUID, "not-a-uuid"])
async def test_create_user_account_rejects_unknown_role(
    database: UserAccountsDatabase,
    roles: dict[str, RoleReference],
    role_id: str | uuid.UUID,
):
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.create_user_account(
            username="operator", password_hash="private-password", role_id=role_id
        )

    assert await database.get_all_user_accounts() == []


@pytest.mark.anyio
async def test_get_all_user_accounts_returns_empty_list(database: UserAccountsDatabase):
    assert await database.get_all_user_accounts() == []


@pytest.mark.anyio
async def test_get_all_user_accounts_returns_all_accounts(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
):
    second = await database.create_user_account(
        username="admin", password_hash="admin-secret", role_id=roles["ADMIN"].role_id
    )

    accounts = await database.get_all_user_accounts()

    assert {account.user_account_id: account for account in accounts} == {
        stored_account.user_account_id: stored_account,
        second.user_account_id: second,
    }


@pytest.mark.anyio
@pytest.mark.parametrize("as_string", [False, True])
async def test_get_user_account_by_id(
    database: UserAccountsDatabase, stored_account: UserAccount, as_string: bool
):
    account_id = stored_account.user_account_id
    result = await database.get_user_account_by_user_account_id(
        user_account_id=str(account_id) if as_string else account_id
    )

    assert result == stored_account


@pytest.mark.anyio
@pytest.mark.parametrize(
    "user_account_id", [_MISSING_UUID, str(_MISSING_UUID), "not-a-uuid"]
)
async def test_get_user_account_by_id_returns_none_when_missing_or_invalid(
    database: UserAccountsDatabase, user_account_id: str | uuid.UUID
):
    assert (
        await database.get_user_account_by_user_account_id(
            user_account_id=user_account_id
        )
        is None
    )


@pytest.mark.anyio
async def test_get_user_account_by_username(
    database: UserAccountsDatabase, stored_account: UserAccount
):
    assert (
        await database.get_user_account_by_username(username=stored_account.username)
        == stored_account
    )
    assert await database.get_user_account_by_username(username="missing") is None


@pytest.mark.anyio
@pytest.mark.parametrize("as_string", [False, True])
@pytest.mark.parametrize(
    "updates",
    [
        {"username": "renamed"},
        {"password_hash": "new-password"},
        {"role": "ADMIN"},
        {"username": "renamed", "password_hash": "new-password", "role": "SPECTATOR"},
        {"username": "", "password_hash": ""},
        {},
    ],
)
async def test_update_user_account_updates_only_provided_fields(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
    as_string: bool,
    updates: dict[str, str],
):
    account_id = stored_account.user_account_id
    role = roles[updates["role"]] if "role" in updates else None
    updated = await database.update_user_account_by_user_account_id(
        user_account_id=str(account_id) if as_string else account_id,
        username=updates.get("username"),
        password_hash=updates.get("password_hash"),
        role_id=None if role is None else role.role_id,
    )

    expected = dataclasses.replace(
        stored_account,
        **{key: value for key, value in updates.items() if key != "role"},
        role=role or stored_account.role,
    )
    assert updated == expected
    assert (
        await database.get_user_account_by_user_account_id(user_account_id=account_id)
        == expected
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "user_account_id", [_MISSING_UUID, str(_MISSING_UUID), "not-a-uuid"]
)
async def test_update_user_account_returns_none_when_missing_or_invalid(
    database: UserAccountsDatabase, user_account_id: str | uuid.UUID
):
    assert (
        await database.update_user_account_by_user_account_id(
            user_account_id=user_account_id, username="renamed"
        )
        is None
    )


@pytest.mark.anyio
@pytest.mark.parametrize("role_id", [_MISSING_UUID, "not-a-uuid"])
async def test_update_user_account_rejects_unknown_role_and_changes_nothing(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    role_id: str | uuid.UUID,
):
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.update_user_account_by_user_account_id(
            user_account_id=stored_account.user_account_id,
            username="renamed",
            role_id=role_id,
        )

    assert await database.get_all_user_accounts() == [stored_account]


@pytest.mark.anyio
async def test_update_user_account_duplicate_username_rolls_back_all_changes(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
):
    second = await database.create_user_account(
        username="admin", password_hash="admin-secret", role_id=roles["ADMIN"].role_id
    )

    with pytest.raises(DatabaseIntegrityError) as error:
        await database.update_user_account_by_user_account_id(
            user_account_id=stored_account.user_account_id,
            username=second.username,
            password_hash="changed-password",
            role_id=roles["SPECTATOR"].role_id,
        )

    assert isinstance(error.value.__cause__, IntegrityError)
    assert error.value.message == (
        "Failed to update the user account. A database constraint was violated."
    )
    assert "changed-password" not in str(error.value)
    assert error.value.detail is None
    assert (
        await database.get_user_account_by_user_account_id(
            user_account_id=stored_account.user_account_id
        )
        == stored_account
    )
    assert (
        await database.get_user_account_by_username(username=second.username) == second
    )


@pytest.mark.anyio
@pytest.mark.parametrize("as_string", [False, True])
async def test_delete_user_account_removes_account(
    database: UserAccountsDatabase, stored_account: UserAccount, as_string: bool
):
    account_id = stored_account.user_account_id

    assert (
        await database.delete_user_account_by_user_account_id(
            user_account_id=str(account_id) if as_string else account_id
        )
        is True
    )
    assert (
        await database.get_user_account_by_user_account_id(user_account_id=account_id)
        is None
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "user_account_id", [_MISSING_UUID, str(_MISSING_UUID), "not-a-uuid"]
)
async def test_delete_user_account_returns_false_when_missing_or_invalid(
    database: UserAccountsDatabase, user_account_id: str | uuid.UUID
):
    assert (
        await database.delete_user_account_by_user_account_id(
            user_account_id=user_account_id
        )
        is False
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method_name",
    [
        "create_user_account",
        "get_all_user_accounts",
        "get_user_account_by_user_account_id",
        "get_user_account_by_username",
        "update_user_account_by_user_account_id",
        "delete_user_account_by_user_account_id",
    ],
)
async def test_database_operations_wrap_sqlalchemy_errors(method_name: str):
    engine = await create_in_memory_test_engine(create_tables=False)
    database = UserAccountsDatabase(
        session_factory=create_session_factory(engine=engine)
    )
    user_account_id = uuid.uuid4()
    arguments = {
        "create_user_account": {
            "username": "operator",
            "password_hash": "private-password",
            "role_id": uuid.uuid4(),
        },
        "get_all_user_accounts": {},
        "get_user_account_by_user_account_id": {"user_account_id": user_account_id},
        "get_user_account_by_username": {"username": "operator"},
        "update_user_account_by_user_account_id": {
            "user_account_id": user_account_id,
            "password_hash": "changed-password",
        },
        "delete_user_account_by_user_account_id": {"user_account_id": user_account_id},
    }
    try:
        with pytest.raises(BaseDatabaseError) as error:
            await getattr(database, method_name)(**arguments[method_name])

        assert type(error.value) is BaseDatabaseError
        assert isinstance(error.value.__cause__, SQLAlchemyError)
        assert error.value.code == "BASE_DATABASE_ERROR"
        assert "private-password" not in str(error.value)
        assert "changed-password" not in str(error.value)
        assert error.value.detail is None
    finally:
        await engine.dispose()


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["create", "update", "delete"])
@pytest.mark.parametrize(
    ("failure", "expected_error"),
    [
        (SQLAlchemyError("Commit failed"), BaseDatabaseError),
        (
            IntegrityError("COMMIT", {}, Exception("Constraint failed")),
            DatabaseIntegrityError,
        ),
    ],
)
async def test_write_commit_failure_rolls_back(
    engine: AsyncEngine,
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    failure: SQLAlchemyError,
    expected_error: type[BaseDatabaseError],
):
    with monkeypatch.context() as patch:
        patch.setattr(
            engine.sync_engine.dialect, "do_commit", Mock(side_effect=failure)
        )

        with pytest.raises(expected_error) as error:
            if operation == "create":
                await database.create_user_account(
                    username="new",
                    password_hash="new-secret",
                    role_id=roles["ADMIN"].role_id,
                )
            elif operation == "update":
                await database.update_user_account_by_user_account_id(
                    user_account_id=stored_account.user_account_id,
                    password_hash="new-secret",
                )
            else:
                await database.delete_user_account_by_user_account_id(
                    user_account_id=stored_account.user_account_id
                )

    assert error.value.__cause__ is failure
    assert type(error.value) is expected_error
    if expected_error is DatabaseIntegrityError:
        assert error.value.message == (
            f"Failed to {operation} the user account. "
            "A database constraint was violated."
        )
    else:
        assert error.value.message == f"Failed to {operation} the user account."
    assert await database.get_all_user_accounts() == [stored_account]


@pytest.mark.anyio
async def test_update_returns_none_when_row_deleted_before_flush(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    monkeypatch: pytest.MonkeyPatch,
):
    with monkeypatch.context() as patch:
        patch.setattr(
            AsyncSession,
            "flush",
            AsyncMock(side_effect=StaleDataError("Row disappeared before update.")),
        )

        result = await database.update_user_account_by_user_account_id(
            user_account_id=stored_account.user_account_id,
            username="renamed",
        )

    assert result is None
    assert await database.get_all_user_accounts() == [stored_account]
