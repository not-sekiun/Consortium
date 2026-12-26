import asyncio
import datetime
import uuid
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from argon2 import PasswordHasher

from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH
from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.engine import create_session_factory
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    EmptyUserAccountPasswordError,
    InvalidUserAccountRoleError,
    InvalidUserAccountUsernameError,
    UserAccountAuthenticationError,
    UserAccountIDNotFoundError,
    UserAccountPasswordTooLongError,
    UserAccountsDatabaseError,
    UserAccountUsernameAlreadyExistsError,
    UserAccountUsernameNotFoundError,
)
from consortium.server.objects.role_objects import RoleReference
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.services.users_service import UsersService
from consortium.server.utils import password_utils
from tests.database_helpers import create_in_memory_test_engine

pytestmark = pytest.mark.anyio

ADMIN = RoleReference(role_id=uuid.uuid4(), name="ADMIN", description="")
OPERATOR = RoleReference(role_id=uuid.uuid4(), name="OPERATOR", description="")
SPECTATOR = RoleReference(role_id=uuid.uuid4(), name="SPECTATOR", description="")


@pytest.fixture
def logging_service() -> LoggingService:
    return LoggingService()


@pytest.fixture
def users_service(logging_service: LoggingService) -> UsersService:
    return UsersService(
        events_service=EventsService(),
        logging_service=logging_service,
        session_lifetime=datetime.timedelta(hours=24),
    )


# The real database, behind a wrapper the service is constructed with, so a test can
# replace any of its methods to make the database fail or to hold a call open.
class _Database:
    def __init__(self, database: UserAccountsDatabase) -> None:
        self.real = database
        self.overrides: dict = {}

    def __getattr__(self, name):
        return self.overrides.get(name) or getattr(self.real, name)


@pytest.fixture
async def database() -> AsyncIterator[_Database]:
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
    yield _Database(
        UserAccountsDatabase(session_factory=create_session_factory(engine=engine))
    )
    await engine.dispose()


@pytest.fixture
def service(
    users_service: UsersService,
    logging_service: LoggingService,
    database: _Database,
) -> UserAccountsService:
    return UserAccountsService(
        users_service=users_service,
        logging_service=logging_service,
        user_accounts_database=database,
    )


# ---------------------------------------------------------------------------
# Creating, finding and deleting accounts
# ---------------------------------------------------------------------------


async def _operator(service: UserAccountsService):
    return await service.create_user_account(
        username="operator", password="password", role_id=OPERATOR.role_id
    )


async def test_an_account_is_created_found_and_deleted(service: UserAccountsService):
    assert (await service.get_all_user_accounts()) == []

    created = await _operator(service)

    assert (created.username, created.role) == ("operator", OPERATOR)
    assert created.password_hash.startswith("$argon2id$")
    assert created.password_hash != "password"
    assert "password" not in repr(created)
    assert created.password_hash not in repr(created)
    assert (await service.get_all_user_accounts()) == [created]
    # An ID is accepted as a `uuid.UUID` or its string form.
    for user_account_id in (created.user_account_id, str(created.user_account_id)):
        assert (
            await service.get_user_account_by_user_account_id(
                user_account_id=user_account_id
            )
            == created
        )
    assert (await service.get_user_account_by_username(username="operator")) == created
    assert (
        await service.authenticate_user_account_credentials(
            username="operator", password="password"
        )
        == created
    )

    await service.delete_user_account_by_user_account_id(
        user_account_id=created.user_account_id
    )

    assert (await service.get_all_user_accounts()) == []


@pytest.mark.parametrize(
    ("method", "arguments", "error"),
    [
        (
            "get_user_account_by_user_account_id",
            {"user_account_id": uuid.uuid4()},
            UserAccountIDNotFoundError,
        ),
        (
            "get_user_account_by_username",
            {"username": "nobody"},
            UserAccountUsernameNotFoundError,
        ),
        (
            "update_user_account_by_user_account_id",
            {"user_account_id": uuid.uuid4(), "username": "renamed"},
            UserAccountIDNotFoundError,
        ),
        (
            "delete_user_account_by_user_account_id",
            {"user_account_id": uuid.uuid4()},
            UserAccountIDNotFoundError,
        ),
        (
            "authenticate_user_account_credentials",
            {"username": "operator", "password": "wrong"},
            UserAccountAuthenticationError,
        ),
        (
            "authenticate_user_account_credentials",
            {"username": "nobody", "password": "password"},
            UserAccountAuthenticationError,
        ),
    ],
)
async def test_missing_accounts_and_wrong_credentials_are_errors(
    service: UserAccountsService, method, arguments, error
):
    await _operator(service)

    with pytest.raises(error):
        await getattr(service, method)(**arguments)


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"username": ""}, InvalidUserAccountUsernameError),
        ({"password": ""}, EmptyUserAccountPasswordError),
        (
            {"password": "x" * (MAX_PASSWORD_LENGTH + 1)},
            UserAccountPasswordTooLongError,
        ),
        ({"role_id": uuid.uuid4()}, InvalidUserAccountRoleError),
        ({"username": "operator"}, UserAccountUsernameAlreadyExistsError),
    ],
)
async def test_invalid_new_accounts_are_refused(
    service: UserAccountsService, fields, error
):
    existing = await _operator(service)

    with pytest.raises(error):
        await service.create_user_account(
            **{"username": "new", "password": "password", "role_id": ADMIN.role_id}
            | fields
        )

    assert (await service.get_all_user_accounts()) == [existing]


# A name that looks like another one could pass for its owner in logs and user lists.
@pytest.mark.parametrize(
    "username",
    ["   ", " admin", "admin ", "a\nb", "admin\n", "admin\x1b[2J", "\u0430dmin"],
)
async def test_usernames_that_could_be_mistaken_are_refused(
    service: UserAccountsService, username
):
    existing = await _operator(service)

    with pytest.raises(InvalidUserAccountUsernameError):
        await service.create_user_account(
            username=username, password="password", role_id=ADMIN.role_id
        )
    with pytest.raises(InvalidUserAccountUsernameError):
        await service.update_user_account_by_user_account_id(
            user_account_id=existing.user_account_id, username=username
        )

    assert (await service.get_all_user_accounts()) == [existing]


async def test_a_username_can_contain_spaces_and_symbols(service: UserAccountsService):
    created = await service.create_user_account(
        username="Ada L. (red-team_1)", password="password", role_id=ADMIN.role_id
    )

    assert created.username == "Ada L. (red-team_1)"


# ---------------------------------------------------------------------------
# Updating accounts
# ---------------------------------------------------------------------------


# Fields left out are unchanged, and submitting a field's current value is a no-op, so a
# client can read an account, edit some of it and submit the whole thing back, as often
# as it likes. In particular an account's own username never conflicts with itself.
@pytest.mark.parametrize(
    ("update", "expected"),
    [
        (
            {"username": "renamed", "password": "new", "role_id": ADMIN.role_id},
            ("renamed", "new", ADMIN),
        ),
        ({"password": "new"}, ("operator", "new", OPERATOR)),
        ({"username": "operator"}, ("operator", "password", OPERATOR)),
        (
            {
                "username": "operator",
                "password": "password",
                "role_id": OPERATOR.role_id,
            },
            ("operator", "password", OPERATOR),
        ),
        (
            {"username": "operator", "role_id": SPECTATOR.role_id},
            ("operator", "password", SPECTATOR),
        ),
        (
            {"username": "renamed", "current_password": "password"},
            ("renamed", "password", OPERATOR),
        ),
    ],
)
async def test_an_update_changes_only_the_fields_it_changes(
    service: UserAccountsService, update, expected
):
    created = await _operator(service)

    for _ in range(2):
        updated = await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id, **update
        )
        username, password, role = expected
        assert (updated.username, updated.role) == (username, role)
        assert await service.password_matches(updated, password)
        if "password" not in update or update["password"] == "password":
            # Resubmitting the current password writes nothing: the salted hash is
            # unchanged.
            assert updated.password_hash == created.password_hash


# Every field is validated before anything is written, and a field submitted unchanged
# does not excuse another from validation.
@pytest.mark.parametrize(
    ("update", "error"),
    [
        ({"username": ""}, InvalidUserAccountUsernameError),
        ({"username": "renamed", "password": ""}, EmptyUserAccountPasswordError),
        (
            {"username": "renamed", "password": "x" * (MAX_PASSWORD_LENGTH + 1)},
            UserAccountPasswordTooLongError,
        ),
        (
            {
                "username": "renamed",
                "current_password": "x" * (MAX_PASSWORD_LENGTH + 1),
            },
            UserAccountAuthenticationError,
        ),
        ({"username": "renamed", "role_id": uuid.uuid4()}, InvalidUserAccountRoleError),
        (
            {"username": "operator", "role_id": uuid.uuid4()},
            InvalidUserAccountRoleError,
        ),
        ({"username": "taken"}, UserAccountUsernameAlreadyExistsError),
        (
            {"username": "renamed", "current_password": "wrong-password"},
            UserAccountAuthenticationError,
        ),
    ],
)
async def test_an_invalid_update_changes_nothing(
    service: UserAccountsService, update, error
):
    await service.create_user_account(
        username="taken", password="password", role_id=OPERATOR.role_id
    )
    created = await _operator(service)

    with pytest.raises(error):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id, **update
        )

    assert (
        await service.get_user_account_by_user_account_id(
            user_account_id=created.user_account_id
        )
        == created
    )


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
    assert persisted.password_hash == successes[0].password_hash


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
    assert captured, "the password update logged nothing"
    assert old_secret not in combined
    assert new_secret not in combined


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
        assert await service.password_matches(session.user_account, "new-password")
        assert session.to_json()["username"] == "operator-renamed"
    assert other_session.user_account is other_account


_DATABASE_METHODS = [
    "create_user_account",
    "get_all_user_accounts",
    "get_user_account_by_user_account_id",
    "get_user_account_by_username",
    "update_user_account_by_user_account_id",
    "delete_user_account_by_user_account_id",
]


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("get_user_account_by_user_account_id", {"user_account_id": None}),
        ("get_user_account_by_username", {"username": "operator"}),
        ("get_all_user_accounts", {}),
        (
            "create_user_account",
            {"username": "new", "password": "private-password", "role_id": None},
        ),
        (
            "update_user_account_by_user_account_id",
            {
                "user_account_id": None,
                "username": "renamed",
                "password": "private-password",
            },
        ),
        ("delete_user_account_by_user_account_id", {"user_account_id": None}),
        (
            "authenticate_user_account_credentials",
            {"username": "operator", "password": "private-password"},
        ),
    ],
)
async def test_database_failures_are_user_accounts_database_errors(
    service, database, method, arguments
):
    account = await _operator(service)
    arguments = {
        key: (account.user_account_id if key == "user_account_id" else ADMIN.role_id)
        if value is None
        else value
        for key, value in arguments.items()
    }
    error = BaseDatabaseError(message="Database unavailable.")
    database.overrides = dict.fromkeys(_DATABASE_METHODS, AsyncMock(side_effect=error))

    with pytest.raises(UserAccountsDatabaseError) as exc_info:
        await getattr(service, method)(**arguments)

    assert exc_info.value.code == "USER_ACCOUNTS_DATABASE_ERROR"
    assert exc_info.value.__cause__ is error
    assert "private-password" not in str(exc_info.value)
    assert "private-password" not in str(exc_info.value.detail)


@pytest.mark.parametrize("operation", ["create", "update"])
async def test_integrity_errors_are_translated(service, database, operation):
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
    database.overrides[database_method] = AsyncMock(
        side_effect=DatabaseIntegrityError(message="Constraint violated.")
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
    service, users_service, database, operation
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )
    session = users_service.create_user(user_account=account)
    database_method = f"{operation}_user_account_by_user_account_id"
    database.overrides[database_method] = AsyncMock(
        return_value=None if operation == "update" else False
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


async def test_concurrent_updates_do_not_restore_stale_privileges_on_live_session(
    service: UserAccountsService,
    users_service: UsersService,
    database,
):
    account = await service.create_user_account(
        username="admin-user",
        password="password",
        role_id=ADMIN.role_id,
    )
    session = users_service.create_user(user_account=account)

    original_update = database.real.update_user_account_by_user_account_id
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

    database.overrides["update_user_account_by_user_account_id"] = delayed_update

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
    database,
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role_id=OPERATOR.role_id,
    )

    original_get_by_username = database.real.get_user_account_by_username
    login_in_db = asyncio.Event()
    release_login = asyncio.Event()

    async def delayed_get_by_username(**kwargs):
        result = await original_get_by_username(**kwargs)
        login_in_db.set()
        await release_login.wait()
        return result

    database.overrides["get_user_account_by_username"] = delayed_get_by_username

    async def login_flow():
        authenticated = await service.authenticate_user_account_credentials(
            username="operator",
            password="password",
        )
        return users_service.create_user(user_account=authenticated)

    async def login_or_fail():
        # The delete may win the race, in which case the login is refused.
        try:
            return await login_flow()
        except UserAccountAuthenticationError:
            return None

    login_task = asyncio.create_task(login_or_fail())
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


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------


async def test_login_succeeds_with_the_right_password_and_fails_with_a_wrong_one(
    service: UserAccountsService,
):
    created = await _operator(service)

    authenticated = await service.authenticate_user_account_credentials(
        username="operator", password="password"
    )
    assert authenticated == created
    with pytest.raises(UserAccountAuthenticationError):
        await service.authenticate_user_account_credentials(
            username="operator", password="Password"
        )


async def test_an_unknown_username_still_runs_the_dummy_verify(
    service: UserAccountsService, monkeypatch
):
    calls: list[str] = []
    real_verify_dummy = password_utils.verify_dummy

    async def spy(password: str) -> None:
        calls.append(password)
        await real_verify_dummy(password)

    monkeypatch.setattr(
        "consortium.server.services.user_accounts_service.verify_dummy", spy
    )

    with pytest.raises(UserAccountAuthenticationError):
        await service.authenticate_user_account_credentials(
            username="nobody", password="whatever"
        )

    assert calls == ["whatever"]


async def test_a_password_changed_during_verification_fails_the_login(
    service: UserAccountsService, monkeypatch
):
    created = await _operator(service)
    real_verify = password_utils.verify_password

    async def verify_then_change_password(password_hash: str, password: str) -> bool:
        matched = await real_verify(password_hash, password)
        monkeypatch.setattr(
            "consortium.server.services.user_accounts_service.verify_password",
            real_verify,
        )
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id, password="changed"
        )
        return matched

    monkeypatch.setattr(
        "consortium.server.services.user_accounts_service.verify_password",
        verify_then_change_password,
    )

    with pytest.raises(UserAccountAuthenticationError):
        await service.authenticate_user_account_credentials(
            username="operator", password="password"
        )


async def test_current_password_is_checked_against_the_hash(
    service: UserAccountsService,
):
    created = await _operator(service)

    with pytest.raises(UserAccountAuthenticationError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            password="new",
            current_password=created.password_hash,
        )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        password="new",
        current_password="password",
    )
    assert updated.password_hash != created.password_hash


async def test_resubmitting_the_same_password_does_not_change_the_hash(
    service: UserAccountsService,
):
    created = await _operator(service)

    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id, password="password"
    )

    assert updated.password_hash == created.password_hash


async def test_login_upgrades_a_hash_made_with_weaker_parameters(
    service: UserAccountsService, users_service: UsersService, monkeypatch
):
    created = await _operator(service)
    session = users_service.create_user(user_account=created)
    monkeypatch.setattr(
        password_utils,
        "_hasher",
        PasswordHasher(time_cost=2, memory_cost=16, parallelism=1),
    )
    assert password_utils.needs_rehash(created.password_hash)

    authenticated = await service.authenticate_user_account_credentials(
        username="operator", password="password"
    )

    assert authenticated.password_hash != created.password_hash
    assert not password_utils.needs_rehash(authenticated.password_hash)
    assert await service.password_matches(authenticated, "password")
    assert (
        await service.get_user_account_by_user_account_id(
            user_account_id=created.user_account_id
        )
    ) == authenticated
    assert session.user_account == authenticated


async def test_an_overlong_login_password_is_refused_without_hashing(
    service: UserAccountsService, monkeypatch
):
    await _operator(service)
    hashed: list[str] = []

    async def spy(*arguments: str) -> bool:
        hashed.append("hashed")
        return False

    for name in ("verify_password", "verify_dummy"):
        monkeypatch.setattr(
            f"consortium.server.services.user_accounts_service.{name}", spy
        )

    for username in ("operator", "nobody"):
        with pytest.raises(UserAccountAuthenticationError):
            await service.authenticate_user_account_credentials(
                username=username, password="x" * (MAX_PASSWORD_LENGTH + 1)
            )

    assert hashed == []
