import asyncio
import uuid
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.engine import create_session_factory
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    EmptyUserAccountPasswordError,
    EmptyUserAccountUsernameError,
    InvalidUserAccountRoleError,
    UserAccountAuthenticationError,
    UserAccountIDNotFoundError,
    UserAccountsDatabaseError,
    UserAccountUsernameAlreadyExistsError,
    UserAccountUsernameNotFoundError,
)
from consortium.server.models.role_models import RoleReferenceModel
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.services.users_service import UsersService
from tests.database_helpers import create_in_memory_test_engine

pytestmark = pytest.mark.anyio

ADMIN = RoleReferenceModel(role_id=uuid.uuid4(), name="ADMIN", description="")
OPERATOR = RoleReferenceModel(role_id=uuid.uuid4(), name="OPERATOR", description="")
SPECTATOR = RoleReferenceModel(role_id=uuid.uuid4(), name="SPECTATOR", description="")


@pytest.fixture
def logging_service() -> LoggingService:
    return LoggingService()


@pytest.fixture
def users_service(logging_service: LoggingService) -> UsersService:
    return UsersService(
        events_service=EventsService(),
        logging_service=logging_service,
    )


@pytest.fixture
async def service(
    users_service: UsersService,
    logging_service: LoggingService,
) -> AsyncIterator[UserAccountsService]:
    engine = await create_in_memory_test_engine()
    async with create_session_factory(engine=engine).begin() as session:
        session.add_all(
            RoleDBModel(
                role_id=role.role_id,
                name=role.name,
                description=role.description,
                permissions=[],
            )
            for role in (ADMIN, OPERATOR, SPECTATOR)
        )
    yield UserAccountsService(
        users_service=users_service,
        logging_service=logging_service,
        user_accounts_database=UserAccountsDatabase(
            session_factory=create_session_factory(engine=engine)
        ),
    )
    await engine.dispose()


# ---------------------------------------------------------------------------
# __str__ / __repr__
# ---------------------------------------------------------------------------


async def test_str_and_repr(service: UserAccountsService):
    assert str(service) == "User Accounts Service"
    assert "UserAccountsService" in repr(service)


# ---------------------------------------------------------------------------
# create_user_account
# ---------------------------------------------------------------------------


async def test_create_user_account(service: UserAccountsService):
    user_account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    assert user_account.username == "operator"
    assert user_account.password == "password"
    assert user_account.role == OPERATOR
    assert (await service.get_all_user_accounts()) == [user_account]


async def test_create_user_account_with_empty_username(service: UserAccountsService):
    with pytest.raises(EmptyUserAccountUsernameError):
        await service.create_user_account(
            username="", password="password", role_id=OPERATOR.role_id
        )


async def test_create_user_account_with_empty_password(service: UserAccountsService):
    with pytest.raises(EmptyUserAccountPasswordError):
        await service.create_user_account(
            username="operator", password="", role_id=OPERATOR.role_id
        )


async def test_create_user_account_with_unknown_role(service: UserAccountsService):
    with pytest.raises(InvalidUserAccountRoleError):
        await service.create_user_account(
            username="operator",
            password="password",
            role_id=uuid.uuid4(),
        )


async def test_create_user_account_with_duplicate_username(
    service: UserAccountsService,
):
    await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(UserAccountUsernameAlreadyExistsError):
        await service.create_user_account(
            username="operator",
            password="different",
            role_id=ADMIN.role_id,
        )


# ---------------------------------------------------------------------------
# get_user_account_by_user_account_id / get_user_account_by_username
# ---------------------------------------------------------------------------


async def test_get_user_account_by_user_account_id(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    # Accepted as both a `uuid.UUID` and its string form.
    assert (
        await service.get_user_account_by_user_account_id(
            user_account_id=created.user_account_id
        )
    ) == created
    assert (
        await service.get_user_account_by_user_account_id(
            user_account_id=str(created.user_account_id)
        )
    ) == created


async def test_get_user_account_by_user_account_id_not_found(
    service: UserAccountsService,
):
    with pytest.raises(UserAccountIDNotFoundError):
        await service.get_user_account_by_user_account_id(user_account_id=uuid.uuid4())


async def test_get_user_account_by_username(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    assert (await service.get_user_account_by_username(username="operator")) == created


async def test_get_user_account_by_username_not_found(service: UserAccountsService):
    with pytest.raises(UserAccountUsernameNotFoundError):
        await service.get_user_account_by_username(username="nobody")


async def test_get_all_user_accounts_is_empty_by_default(service: UserAccountsService):
    assert (await service.get_all_user_accounts()) == []


# ---------------------------------------------------------------------------
# update_user_account_by_user_account_id
# ---------------------------------------------------------------------------


async def test_update_user_account_fields(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="renamed",
        password="new-password",
        role_id=ADMIN.role_id,
    )
    assert updated.username == "renamed"
    assert updated.password == "new-password"
    assert updated.role == ADMIN


async def test_update_user_account_leaves_none_fields_unchanged(
    service: UserAccountsService,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        password="new-password",
    )
    assert updated.username == "operator"
    assert updated.role == OPERATOR
    assert updated.password == "new-password"


async def test_update_user_account_not_found(service: UserAccountsService):
    with pytest.raises(UserAccountIDNotFoundError):
        await service.update_user_account_by_user_account_id(
            user_account_id=uuid.uuid4(),
            username="renamed",
        )


async def test_update_user_account_with_empty_username(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(EmptyUserAccountUsernameError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="",
        )


async def test_update_user_account_with_empty_password(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(EmptyUserAccountPasswordError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            password="",
        )


async def test_update_user_account_with_unknown_role(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(InvalidUserAccountRoleError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            role_id=uuid.uuid4(),
        )


async def test_update_user_account_to_another_accounts_username(
    service: UserAccountsService,
):
    await service.create_user_account(
        username="taken",
        password="password",
        role_id=OPERATOR.role_id,
    )
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(UserAccountUsernameAlreadyExistsError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="taken",
        )


async def test_update_user_account_to_its_own_username_is_a_no_op(
    service: UserAccountsService,
):
    # The uniqueness scan has to exclude the account being updated. Scanning every
    # account meant an account found itself and reported a conflict with itself, so
    # re-submitting an unchanged username failed with a 409 through
    # `PATCH /api/user-accounts/me`.
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="operator",
    )
    assert updated.username == "operator"


async def test_update_user_account_to_its_own_username_is_repeatable(
    service: UserAccountsService,
):
    # A `PATCH` has to stay idempotent: a client retrying after a timeout must not be
    # told its own submitted state conflicts with something.
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    for _ in range(3):
        updated = await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="operator",
        )
        assert updated.username == "operator"


async def test_update_user_account_resubmitting_every_field_unchanged_is_a_no_op(
    service: UserAccountsService,
):
    # The read-modify-write pattern: a client reads an account, changes nothing and
    # submits the whole thing back.
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    assert updated.username == "operator"
    assert updated.password == "password"
    assert updated.role == OPERATOR


async def test_update_user_account_changes_one_field_alongside_unchanged_ones(
    service: UserAccountsService,
):
    # The case the read-modify-write pattern actually produces: one field edited, the
    # rest submitted back as they were. The unchanged username must not block the
    # change to the role.
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="operator",
        role_id=SPECTATOR.role_id,
    )
    assert updated.username == "operator"
    assert updated.role == SPECTATOR


async def test_update_user_account_to_another_accounts_username_still_conflicts(
    service: UserAccountsService,
):
    # Excluding the account from its own uniqueness scan must not weaken the check
    # against every other account.
    await service.create_user_account(
        username="taken",
        password="password",
        role_id=OPERATOR.role_id,
    )
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(UserAccountUsernameAlreadyExistsError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="taken",
        )
    assert (
        await service.get_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
        )
    ).username == "operator"


async def test_update_user_account_with_unknown_role_raises_alongside_unchanged_username(
    service: UserAccountsService,
):
    # A no op on one field must not short-circuit validation of another. The username
    # here is unchanged; the role is still rejected.
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(InvalidUserAccountRoleError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="operator",
            role_id=uuid.uuid4(),
        )


@pytest.mark.parametrize(
    ("invalid_fields", "expected_exception"),
    [
        ({"password": ""}, EmptyUserAccountPasswordError),
        ({"role_id": uuid.uuid4()}, InvalidUserAccountRoleError),
    ],
)
async def test_update_user_account_validates_all_fields_before_mutating(
    service: UserAccountsService,
    invalid_fields,
    expected_exception,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )

    with pytest.raises(expected_exception):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="renamed",
            **invalid_fields,
        )

    persisted = await service.get_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
    )
    assert persisted.username == "operator"
    assert persisted.password == "password"
    assert persisted.role == OPERATOR


async def test_update_user_account_with_matching_current_password(
    service: UserAccountsService,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="renamed",
        password="new-password",
        current_password="password",
    )
    assert updated.username == "renamed"
    assert updated.password == "new-password"


async def test_update_user_account_with_wrong_current_password_changes_nothing(
    service: UserAccountsService,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(UserAccountAuthenticationError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="renamed",
            password="new-password",
            current_password="wrong-password",
        )
    persisted = await service.get_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
    )
    assert persisted.username == "operator"
    assert persisted.password == "password"


async def test_concurrent_password_changes_with_the_same_current_password(
    service: UserAccountsService,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    results = await asyncio.gather(
        service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            password="first-new-password",
            current_password="password",
        ),
        service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            password="second-new-password",
            current_password="password",
        ),
        return_exceptions=True,
    )
    failures = [r for r in results if isinstance(r, Exception)]
    successes = [r for r in results if not isinstance(r, Exception)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], UserAccountAuthenticationError)
    persisted = await service.get_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
    )
    assert persisted.password == successes[0].password


async def test_password_update_never_logs_passwords_even_with_log_secrets(
    service: UserAccountsService,
    logging_service: LoggingService,
):
    from loguru import logger

    old_secret = "old-super-secret-pw"
    new_secret = "new-super-secret-pw"
    created = await service.create_user_account(
        username="operator",
        password=old_secret,
        role_id=OPERATOR.role_id,
    )
    logging_service.logging_config.log_secrets = True
    captured: list[str] = []
    sink_id = logger.add(lambda message: captured.append(str(message)), level="DEBUG")
    try:
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            password=new_secret,
            current_password=old_secret,
        )
    finally:
        logger.remove(sink_id)

    combined = "\n".join(captured)
    assert "Updated password for user account" in combined
    assert old_secret not in combined
    assert new_secret not in combined


# ---------------------------------------------------------------------------
# delete_user_account_by_user_account_id
# ---------------------------------------------------------------------------


async def test_delete_user_account(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    await service.delete_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
    )
    assert (await service.get_all_user_accounts()) == []


async def test_delete_user_account_not_found(service: UserAccountsService):
    with pytest.raises(UserAccountIDNotFoundError):
        await service.delete_user_account_by_user_account_id(
            user_account_id=uuid.uuid4()
        )


# ---------------------------------------------------------------------------
# authenticate_user_account_credentials
# ---------------------------------------------------------------------------


async def test_authenticate_user_account_credentials(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    authenticated = await service.authenticate_user_account_credentials(
        username="operator",
        password="password",
    )
    assert authenticated == created


async def test_authenticate_user_account_credentials_wrong_password(
    service: UserAccountsService,
):
    await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    with pytest.raises(UserAccountAuthenticationError):
        await service.authenticate_user_account_credentials(
            username="operator",
            password="wrong",
        )


async def test_authenticate_user_account_credentials_unknown_username(
    service: UserAccountsService,
):
    with pytest.raises(UserAccountAuthenticationError):
        await service.authenticate_user_account_credentials(
            username="nobody",
            password="password",
        )


# ---------------------------------------------------------------------------
# Session independence from account mutation mechanism
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_update_user_account_leaves_sessions_active_and_reflects_live_account_fields(
    service: UserAccountsService,
    users_service: UsersService,
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    sessions = [users_service.create_user(user_account=account) for _ in range(2)]
    other_account = await service.create_user_account(
        username="other",
        password="other-password",
        role_id=ADMIN.role_id,
    )
    other_session = users_service.create_user(user_account=other_account)
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
        username="operator-renamed",
        password="new-password",
        role_id=SPECTATOR.role_id,
    )
    for session in sessions:
        assert users_service.has_active_session(user_id=session.user_id)
        assert session.user_account is updated
        assert session.username == "operator-renamed"
        assert session.role == SPECTATOR
        assert session.user_account.password == "new-password"
        assert session.to_json()["username"] == "operator-renamed"
    assert other_session.user_account is other_account


@pytest.mark.parametrize(
    ("service_method", "database_method", "arguments", "operation"),
    [
        (
            "get_user_account_by_user_account_id",
            "get_user_account_by_user_account_id",
            {"user_account_id": None},
            "retrieve the user account",
        ),
        (
            "get_user_account_by_username",
            "get_user_account_by_username",
            {"username": "operator"},
            "retrieve the user account",
        ),
        (
            "get_all_user_accounts",
            "get_all_user_accounts",
            {},
            "retrieve all user accounts",
        ),
        (
            "create_user_account",
            "create_user_account",
            {
                "username": "new",
                "password": "private-password",
                "role_id": ADMIN.role_id,
            },
            "create the user account",
        ),
        (
            "update_user_account_by_user_account_id",
            "get_user_account_by_username",
            {"user_account_id": None, "username": "renamed"},
            "retrieve the user account",
        ),
        (
            "update_user_account_by_user_account_id",
            "update_user_account_by_user_account_id",
            {"user_account_id": None, "password": "private-password"},
            "update the user account",
        ),
        (
            "delete_user_account_by_user_account_id",
            "delete_user_account_by_user_account_id",
            {"user_account_id": None},
            "delete the user account",
        ),
        (
            "authenticate_user_account_credentials",
            "get_user_account_by_username",
            {"username": "operator", "password": "private-password"},
            "retrieve the user account",
        ),
    ],
)
async def test_database_errors_are_wrapped(
    service,
    monkeypatch,
    service_method,
    database_method,
    arguments,
    operation,
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    arguments = dict(arguments)
    if "user_account_id" in arguments:
        arguments["user_account_id"] = account.user_account_id
    error = BaseDatabaseError(message="Database unavailable.")
    monkeypatch.setattr(
        service._user_accounts_database,
        database_method,
        AsyncMock(side_effect=error),
    )
    with pytest.raises(UserAccountsDatabaseError) as exc_info:
        await getattr(service, service_method)(**arguments)
    assert exc_info.value.code == "USER_ACCOUNTS_DATABASE_ERROR"
    assert exc_info.value.message == f"Failed to {operation}. Database unavailable."
    assert exc_info.value.detail == {
        "operation": operation,
        "underlying_error": "Database unavailable.",
    }
    assert exc_info.value.__cause__ is error
    assert "private-password" not in str(exc_info.value)
    assert "private-password" not in str(exc_info.value.detail)


@pytest.mark.parametrize("operation", ["create", "update"])
async def test_integrity_errors_are_translated(service, monkeypatch, operation):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    database_method = (
        "update_user_account_by_user_account_id"
        if operation == "update"
        else "create_user_account"
    )
    monkeypatch.setattr(
        service._user_accounts_database,
        database_method,
        AsyncMock(side_effect=DatabaseIntegrityError(message="Constraint violated.")),
    )
    with pytest.raises(UserAccountUsernameAlreadyExistsError) as exc_info:
        if operation == "create":
            await service.create_user_account(
                username="racing",
                password="private-password",
                role_id=ADMIN.role_id,
            )
        else:
            await service.update_user_account_by_user_account_id(
                user_account_id=account.user_account_id,
                username="racing",
                password="private-password",
            )
    assert "racing" in exc_info.value.message
    assert exc_info.value.__suppress_context__
    assert exc_info.value.__cause__ is None
    assert "private-password" not in str(exc_info.value)
    assert "private-password" not in str(exc_info.value.detail)
    assert (
        await service.get_user_account_by_user_account_id(
            user_account_id=account.user_account_id,
        )
    ) == account


@pytest.mark.parametrize("operation", ["update", "delete"])
async def test_concurrent_delete_is_reported_as_not_found(
    service, users_service, monkeypatch, operation
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    session = users_service.create_user(user_account=account)
    database_method = f"{operation}_user_account_by_user_account_id"
    monkeypatch.setattr(
        service._user_accounts_database,
        database_method,
        AsyncMock(return_value=None if operation == "update" else False),
    )
    with pytest.raises(UserAccountIDNotFoundError) as exc_info:
        if operation == "update":
            await service.update_user_account_by_user_account_id(
                user_account_id=str(account.user_account_id),
                username="renamed",
            )
        else:
            await service.delete_user_account_by_user_account_id(
                user_account_id=str(account.user_account_id),
            )
    assert exc_info.value.detail == {"user_account_id": str(account.user_account_id)}
    assert session.user_account == account
    assert users_service.has_active_session(user_id=session.user_id)


async def test_unchanged_fields_skip_database_write(service, monkeypatch):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    update = AsyncMock()
    lookup = AsyncMock()
    monkeypatch.setattr(
        service._user_accounts_database,
        "update_user_account_by_user_account_id",
        update,
    )
    monkeypatch.setattr(
        service._user_accounts_database, "get_user_account_by_username", lookup
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
        username=account.username,
        password=account.password,
        role_id=account.role.role_id,
    )
    assert updated == account
    update.assert_not_awaited()
    lookup.assert_not_awaited()


async def test_concurrent_updates_do_not_restore_stale_privileges_on_live_session(
    service: UserAccountsService,
    users_service: UsersService,
    monkeypatch: pytest.MonkeyPatch,
):
    account = await service.create_user_account(
        username="admin-user",
        password="password",
        role_id=ADMIN.role_id,
    )
    session = users_service.create_user(user_account=account)

    original_update = (
        service._user_accounts_database.update_user_account_by_user_account_id
    )
    first_update_in_db = asyncio.Event()
    release_first_update = asyncio.Event()
    call_count = 0

    async def delayed_update(**kwargs):
        nonlocal call_count
        call_count += 1
        result = await original_update(**kwargs)
        if call_count == 1:
            first_update_in_db.set()
            await release_first_update.wait()
        return result

    monkeypatch.setattr(
        service._user_accounts_database,
        "update_user_account_by_user_account_id",
        delayed_update,
    )

    rename_task = asyncio.create_task(
        service.update_user_account_by_user_account_id(
            user_account_id=account.user_account_id,
            username="admin-renamed",
        ),
    )
    await first_update_in_db.wait()

    downgrade_task = asyncio.create_task(
        service.update_user_account_by_user_account_id(
            user_account_id=account.user_account_id,
            role_id=SPECTATOR.role_id,
        ),
    )
    await asyncio.sleep(0)
    release_first_update.set()

    await asyncio.gather(rename_task, downgrade_task)

    stored = await service.get_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
    )
    assert stored.username == "admin-renamed"
    assert stored.role == SPECTATOR
    assert session.username == stored.username
    assert session.role == stored.role


async def test_concurrent_login_and_account_delete_leaves_no_active_session(
    service: UserAccountsService,
    users_service: UsersService,
    monkeypatch: pytest.MonkeyPatch,
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )

    original_get_by_username = (
        service._user_accounts_database.get_user_account_by_username
    )
    login_in_db = asyncio.Event()
    release_login = asyncio.Event()

    async def delayed_get_by_username(**kwargs):
        result = await original_get_by_username(**kwargs)
        login_in_db.set()
        await release_login.wait()
        return result

    monkeypatch.setattr(
        service._user_accounts_database,
        "get_user_account_by_username",
        delayed_get_by_username,
    )

    async def login_flow():
        authenticated = await service.authenticate_user_account_credentials(
            username="operator",
            password="password",
        )
        return users_service.create_user(user_account=authenticated)

    login_task = asyncio.create_task(login_flow())
    await login_in_db.wait()

    delete_task = asyncio.create_task(
        service.delete_user_account_by_user_account_id(
            user_account_id=account.user_account_id,
        ),
    )
    await asyncio.sleep(0)
    release_login.set()

    await asyncio.gather(login_task, delete_task)

    assert (
        users_service.get_users_by_user_account_id(
            user_account_id=account.user_account_id,
        )
        == []
    )
