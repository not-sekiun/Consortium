import dataclasses
import pathlib
import sqlite3
import uuid
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import (
    create_engine as create_sync_engine,
    delete,
    event,
)
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.server.database.database_models import (
    Base,
    RoleDBModel,
    UserAccountDBModel,
)
from consortium.server.database.engine import create_engine, create_session_factory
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
    return await database.create(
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
    created = await database.create(
        username="operator",
        password_hash="private-password",
        role_id=str(role_id) if as_string else role_id,
    )

    assert (created.username, created.password_hash) == ("operator", "private-password")
    assert created.role == roles["OPERATOR"]
    assert await database.find(user_account_id=created.user_account_id) == created


@pytest.mark.anyio
async def test_create_user_account_rejects_duplicate_username(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
):
    with pytest.raises(DatabaseIntegrityError) as error:
        await database.create(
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
    assert await database.get_all() == [stored_account]


@pytest.mark.anyio
@pytest.mark.parametrize("role_id", [_MISSING_UUID, "not-a-uuid"])
async def test_create_user_account_rejects_unknown_role(
    database: UserAccountsDatabase,
    roles: dict[str, RoleReference],
    role_id: str | uuid.UUID,
):
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.create(
            username="operator", password_hash="private-password", role_id=role_id
        )

    assert await database.get_all() == []


@pytest.mark.anyio
async def test_get_all_user_accounts_returns_empty_list(database: UserAccountsDatabase):
    assert await database.get_all() == []


@pytest.mark.anyio
async def test_get_all_user_accounts_returns_all_accounts(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
):
    second = await database.create(
        username="admin", password_hash="admin-secret", role_id=roles["ADMIN"].role_id
    )

    accounts = await database.get_all()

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
    result = await database.find(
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
    assert await database.find(user_account_id=user_account_id) is None


@pytest.mark.anyio
async def test_get_user_account_by_username(
    database: UserAccountsDatabase, stored_account: UserAccount
):
    assert (
        await database.find_by_username(username=stored_account.username)
        == stored_account
    )
    assert await database.find_by_username(username="missing") is None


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
    updated = await database.update(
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
    assert await database.find(user_account_id=account_id) == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    "user_account_id", [_MISSING_UUID, str(_MISSING_UUID), "not-a-uuid"]
)
async def test_update_user_account_returns_none_when_missing_or_invalid(
    database: UserAccountsDatabase, user_account_id: str | uuid.UUID
):
    assert (
        await database.update(user_account_id=user_account_id, username="renamed")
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
        await database.update(
            user_account_id=stored_account.user_account_id,
            username="renamed",
            role_id=role_id,
        )

    assert await database.get_all() == [stored_account]


@pytest.mark.anyio
async def test_update_user_account_duplicate_username_rolls_back_all_changes(
    database: UserAccountsDatabase,
    stored_account: UserAccount,
    roles: dict[str, RoleReference],
):
    second = await database.create(
        username="admin", password_hash="admin-secret", role_id=roles["ADMIN"].role_id
    )

    with pytest.raises(DatabaseIntegrityError) as error:
        await database.update(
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
        await database.find(user_account_id=stored_account.user_account_id)
        == stored_account
    )
    assert await database.find_by_username(username=second.username) == second


@pytest.mark.anyio
@pytest.mark.parametrize("as_string", [False, True])
async def test_delete_user_account_removes_account(
    database: UserAccountsDatabase, stored_account: UserAccount, as_string: bool
):
    account_id = stored_account.user_account_id

    assert (
        await database.delete(
            user_account_id=str(account_id) if as_string else account_id
        )
        is True
    )
    assert await database.find(user_account_id=account_id) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "user_account_id", [_MISSING_UUID, str(_MISSING_UUID), "not-a-uuid"]
)
async def test_delete_user_account_returns_false_when_missing_or_invalid(
    database: UserAccountsDatabase, user_account_id: str | uuid.UUID
):
    assert await database.delete(user_account_id=user_account_id) is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method_name",
    [
        "create",
        "get_all",
        "find",
        "find_by_username",
        "update",
        "delete",
    ],
)
async def test_database_operations_wrap_sqlalchemy_errors(method_name: str):
    engine = await create_in_memory_test_engine(create_tables=False)
    database = UserAccountsDatabase(
        session_factory=create_session_factory(engine=engine)
    )
    user_account_id = uuid.uuid4()
    arguments = {
        "create": {
            "username": "operator",
            "password_hash": "private-password",
            "role_id": uuid.uuid4(),
        },
        "get_all": {},
        "find": {"user_account_id": user_account_id},
        "find_by_username": {"username": "operator"},
        "update": {
            "user_account_id": user_account_id,
            "password_hash": "changed-password",
        },
        "delete": {"user_account_id": user_account_id},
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
                await database.create(
                    username="new",
                    password_hash="new-secret",
                    role_id=roles["ADMIN"].role_id,
                )
            elif operation == "update":
                await database.update(
                    user_account_id=stored_account.user_account_id,
                    password_hash="new-secret",
                )
            else:
                await database.delete(user_account_id=stored_account.user_account_id)

    assert error.value.__cause__ is failure
    assert type(error.value) is expected_error
    if expected_error is DatabaseIntegrityError:
        assert error.value.message == (
            f"Failed to {operation} the user account. "
            "A database constraint was violated."
        )
    else:
        assert error.value.message == f"Failed to {operation} the user account."
    assert await database.get_all() == [stored_account]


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

        result = await database.update(
            user_account_id=stored_account.user_account_id,
            username="renamed",
        )

    assert result is None
    assert await database.get_all() == [stored_account]


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["create", "update"])
async def test_a_role_cannot_be_deleted_between_its_check_and_the_write(
    tmp_path: pathlib.Path, operation: str
):
    # The in-memory database has a single connection, so only a file can have two writers.
    path = (tmp_path / "accounts.db").as_posix()
    engine = create_engine(f"sqlite+aiosqlite:///{path}")
    other_writer = create_sync_engine(f"sqlite:///{path}", connect_args={"timeout": 0})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = create_session_factory(engine=engine)
        kept = RoleDBModel(name="KEPT", description="", permissions=[])
        contested = RoleDBModel(name="CONTESTED", description="", permissions=[])
        async with session_factory.begin() as session:
            session.add_all([kept, contested])
        database = UserAccountsDatabase(session_factory=session_factory)
        account = await database.create(
            username="existing", password_hash="hash", role_id=kept.role_id
        )
        attempts = []

        # Tries to delete the role right after it was checked, before the account is
        # written.
        def _delete_role(_conn, _cursor, statement, _parameters, _context, _many):
            if attempts or not (
                "FROM roles" in statement or statement.startswith("UPDATE roles")
            ):
                return
            try:
                with other_writer.begin() as conn:
                    conn.execute(
                        delete(RoleDBModel).where(
                            RoleDBModel.role_id == contested.role_id
                        )
                    )
                attempts.append("deleted")
            except OperationalError as exc:
                if (
                    isinstance(exc.orig, sqlite3.OperationalError)
                    and exc.orig.sqlite_errorcode == sqlite3.SQLITE_BUSY
                ):
                    attempts.append("locked")
                else:
                    raise

        event.listen(engine.sync_engine, "after_cursor_execute", _delete_role)

        if operation == "create":
            written = await database.create(
                username="new", password_hash="hash", role_id=contested.role_id
            )
        else:
            written = await database.update(
                user_account_id=account.user_account_id, role_id=contested.role_id
            )

        assert attempts == ["locked"]
        assert written is not None
        assert written.role == contested.to_domain_reference()
    finally:
        other_writer.dispose()
        await engine.dispose()


_ALICE = uuid.UUID("3fa80000-0000-4000-8000-000000000003")
# Two names that differ only in case, so the ID decides between them.
_BOB_LOW = uuid.UUID("3fa81000-0000-4000-8000-000000000001")
_BOB_HIGH = uuid.UUID("3fa90000-0000-4000-8000-000000000002")
_CARL = uuid.UUID("f0000000-0000-4000-8000-000000000000")
_ALL = [_ALICE, _BOB_LOW, _BOB_HIGH, _CARL]


# Inserted directly, to choose the IDs.
@pytest.fixture
async def listed_accounts(engine: AsyncEngine, roles: dict[str, RoleReference]) -> None:
    async with create_session_factory(engine=engine).begin() as session:
        for user_account_id, username, role in (
            (_CARL, "Carl_x", "ADMIN"),
            (_BOB_HIGH, "Bob", "OPERATOR"),
            (_BOB_LOW, "bob", "OPERATOR"),
            (_ALICE, "alice 100%", "OPERATOR"),
        ):
            session.add(
                UserAccountDBModel(
                    user_account_id=user_account_id,
                    username=username,
                    password_hash="private-password",
                    role_id=roles[role].role_id,
                )
            )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, _ALL),
        ({"sort": "-username"}, _ALL[::-1]),
        ({"ids": [_CARL, _ALICE, uuid.UUID(int=0)]}, [_ALICE, _CARL]),
        ({"ids": []}, []),
        ({"id_prefix": "3FA8-0"}, [_ALICE]),
        ({"id_prefix": "3"}, [_ALICE, _BOB_LOW, _BOB_HIGH]),
        ({"id_prefix": str(_CARL)}, [_CARL]),
        ({"id_prefix": "xyz"}, []),
        ({"search": "BOB"}, [_BOB_LOW, _BOB_HIGH]),
        ({"search": "bob\x00x"}, []),
        ({"search": "%"}, [_ALICE]),
        ({"search": "_"}, [_CARL]),
        ({"limit": 2, "offset": 1}, [_BOB_LOW, _BOB_HIGH]),
        # Filtered, then sorted, then paged.
        (
            {
                "ids": [_ALICE, _BOB_LOW, _CARL],
                "id_prefix": "3",
                "sort": "-username",
                "limit": 1,
                "offset": 1,
            },
            [_ALICE],
        ),
    ],
)
async def test_get_all_user_accounts_filters_sorts_and_pages(
    database: UserAccountsDatabase, listed_accounts: None, filters, expected
):
    accounts = await database.get_all(**filters)

    assert [account.user_account_id for account in accounts] == expected


@pytest.mark.anyio
async def test_get_all_user_accounts_filters_by_role_with_other_filters(
    database: UserAccountsDatabase,
    listed_accounts: None,
    roles: dict[str, RoleReference],
):
    accounts = await database.get_all(
        role_id=roles["OPERATOR"].role_id, search="b", limit=1, offset=1
    )

    assert [account.user_account_id for account in accounts] == [_BOB_HIGH]


# SQLite's own `lower` leaves these letters as they are, and PostgreSQL's does not.
@pytest.mark.anyio
async def test_get_all_user_accounts_ignores_the_case_of_every_letter(
    database: UserAccountsDatabase, roles: dict[str, RoleReference]
):
    for username in ("Éva", "éric"):
        await database.create(
            username=username,
            password_hash="private-password",
            role_id=roles["OPERATOR"].role_id,
        )

    found = await database.get_all(search="ÉV")
    found_in_lowercase = await database.get_all(search="év")
    ordered = await database.get_all(sort="username")

    assert [account.username for account in found] == ["Éva"]
    assert [account.username for account in found_in_lowercase] == ["Éva"]
    assert [account.username for account in ordered] == ["éric", "Éva"]


# More than either database takes as bound parameters.
@pytest.mark.anyio
async def test_get_all_user_accounts_takes_any_number_of_ids(
    database: UserAccountsDatabase, listed_accounts: None
):
    ids = [uuid.uuid4() for _ in range(40_000)] + [_CARL]

    accounts = await database.get_all(ids=ids)

    assert [account.user_account_id for account in accounts] == [_CARL]


@pytest.mark.anyio
async def test_get_all_with_no_ids_does_not_query():
    database = UserAccountsDatabase(
        session_factory=Mock(side_effect=AssertionError("A session was opened."))
    )

    assert await database.get_all(ids=[]) == []
