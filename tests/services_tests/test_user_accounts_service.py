import asyncio
import json
import pathlib
import uuid
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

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
    UserAccountsFileEncodingError,
    UserAccountsFileJSONError,
    UserAccountsFileSchemaError,
    UserAccountsFileSystemError,
    UserAccountUsernameAlreadyExistsError,
    UserAccountUsernameNotFoundError,
)
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.services.users_service import UsersService
from tests.database_helpers import create_in_memory_test_engine

pytestmark = pytest.mark.anyio

# A username carrying non-ASCII characters to verify explicit UTF-8 decoding.
_NON_ASCII_USERNAME = "wörker"


@pytest.fixture
def role_permissions_file(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "role_permissions.json"
    path.write_text(
        json.dumps(
            {
                "ADMIN": [str(UserPermissions.READ_ALL_USER_ACCOUNTS)],
                "OPERATOR": [str(UserPermissions.READ_OWN_USER_ACCOUNT)],
                "SPECTATOR": [str(UserPermissions.READ_OWN_USER_ACCOUNT)],
            },
        ),
    )
    return path


@pytest.fixture
def authorization_service(role_permissions_file: pathlib.Path) -> AuthorizationService:
    service = AuthorizationService(role_permissions_json_file=role_permissions_file)
    service.load_server_role_permissions()
    return service


@pytest.fixture
def user_accounts_file(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "user_accounts.json"


@pytest.fixture
def logging_service() -> LoggingService:
    return LoggingService()


@pytest.fixture
def users_service(
    authorization_service: AuthorizationService,
    logging_service: LoggingService,
) -> UsersService:
    return UsersService(
        events_service=EventsService(),
        authorization_service=authorization_service,
        logging_service=logging_service,
    )


@pytest.fixture
async def service(
    authorization_service: AuthorizationService,
    users_service: UsersService,
    logging_service: LoggingService,
) -> AsyncIterator[UserAccountsService]:
    engine = await create_in_memory_test_engine()
    yield UserAccountsService(
        authorization_service=authorization_service,
        users_service=users_service,
        logging_service=logging_service,
        user_accounts_database=UserAccountsDatabase(
            session_factory=create_session_factory(engine=engine)
        ),
    )
    await engine.dispose()


def _write_accounts_file(path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def _raise_oserror(*args, **kwargs):
    # Stands in for the residual `OSError` family (ENOSPC, EIO, a TOCTOU unlink between
    # the existence check and the open) that no pre-flight check can rule out.
    raise OSError(5, "Input/output error")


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
        role="OPERATOR",
    )
    assert user_account.username == "operator"
    assert user_account.password == "password"
    assert user_account.role == "OPERATOR"
    assert (await service.get_all_user_accounts()) == [user_account]


async def test_create_user_account_with_empty_username(service: UserAccountsService):
    with pytest.raises(EmptyUserAccountUsernameError):
        await service.create_user_account(
            username="", password="password", role="OPERATOR"
        )


async def test_create_user_account_with_empty_password(service: UserAccountsService):
    with pytest.raises(EmptyUserAccountPasswordError):
        await service.create_user_account(
            username="operator", password="", role="OPERATOR"
        )


async def test_create_user_account_with_unknown_role(service: UserAccountsService):
    with pytest.raises(InvalidUserAccountRoleError):
        await service.create_user_account(
            username="operator",
            password="password",
            role="NOT_A_ROLE",
        )


async def test_create_user_account_with_duplicate_username(
    service: UserAccountsService,
):
    await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
    )
    with pytest.raises(UserAccountUsernameAlreadyExistsError):
        await service.create_user_account(
            username="operator",
            password="different",
            role="ADMIN",
        )


# ---------------------------------------------------------------------------
# get_user_account_by_user_account_id / get_user_account_by_username
# ---------------------------------------------------------------------------


async def test_get_user_account_by_user_account_id(service: UserAccountsService):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="renamed",
        password="new-password",
        role="ADMIN",
    )
    assert updated.username == "renamed"
    assert updated.password == "new-password"
    assert updated.role == "ADMIN"


async def test_update_user_account_leaves_none_fields_unchanged(
    service: UserAccountsService,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        password="new-password",
    )
    assert updated.username == "operator"
    assert updated.role == "OPERATOR"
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
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
    )
    with pytest.raises(InvalidUserAccountRoleError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            role="NOT_A_ROLE",
        )


async def test_update_user_account_to_another_accounts_username(
    service: UserAccountsService,
):
    await service.create_user_account(
        username="taken",
        password="password",
        role="OPERATOR",
    )
    created = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="operator",
        password="password",
        role="OPERATOR",
    )
    assert updated.username == "operator"
    assert updated.password == "password"
    assert updated.role == "OPERATOR"


async def test_update_user_account_changes_one_field_alongside_unchanged_ones(
    service: UserAccountsService,
):
    # The case the read-modify-write pattern actually produces: one field edited, the
    # rest submitted back as they were. The unchanged username must not block the
    # change to the role.
    created = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
    )
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=created.user_account_id,
        username="operator",
        role="SPECTATOR",
    )
    assert updated.username == "operator"
    assert updated.role == "SPECTATOR"


async def test_update_user_account_to_another_accounts_username_still_conflicts(
    service: UserAccountsService,
):
    # Excluding the account from its own uniqueness scan must not weaken the check
    # against every other account.
    await service.create_user_account(
        username="taken",
        password="password",
        role="OPERATOR",
    )
    created = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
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
        role="OPERATOR",
    )
    with pytest.raises(InvalidUserAccountRoleError):
        await service.update_user_account_by_user_account_id(
            user_account_id=created.user_account_id,
            username="operator",
            role="NOT_A_ROLE",
        )


@pytest.mark.parametrize(
    ("invalid_fields", "expected_exception"),
    [
        ({"password": ""}, EmptyUserAccountPasswordError),
        ({"role": "NOT_A_ROLE"}, InvalidUserAccountRoleError),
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
        role="OPERATOR",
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
    assert persisted.role == "OPERATOR"


async def test_update_user_account_with_matching_current_password(
    service: UserAccountsService,
):
    created = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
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
        role="OPERATOR",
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
# read_user_accounts_from_user_accounts_file: path level failures
# ---------------------------------------------------------------------------


async def test_read_user_accounts_file_not_found(
    service: UserAccountsService,
    tmp_path: pathlib.Path,
):
    # Left to `open()` rather than pre-checked, so this asserts the wrapping works.
    with pytest.raises(UserAccountsFileSystemError) as exc_info:
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=tmp_path / "missing.json",
        )
    assert "FileNotFoundError" in exc_info.value.detail["underlying_error"]


async def test_read_user_accounts_filepath_is_directory(
    service: UserAccountsService,
    tmp_path: pathlib.Path,
):
    # Pre-checked rather than left to `open()`, because Windows reports opening a
    # directory as `PermissionError`, which names the wrong problem. The message has to
    # say it is a directory whatever the platform.
    directory = tmp_path / "accounts_dir"
    directory.mkdir()
    with pytest.raises(UserAccountsFileSystemError) as exc_info:
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=directory,
        )
    assert "directory" in exc_info.value.message


async def test_read_user_accounts_wraps_oserror(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _write_accounts_file(path=user_accounts_file, entries=[])
    monkeypatch.setattr(pathlib.Path, "open", _raise_oserror)
    with pytest.raises(UserAccountsFileSystemError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_wraps_permission_error(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # `PermissionError` used to have its own `UserAccountsFileReadAccessError`. It is now
    # folded into the single filesystem error alongside the rest of the `OSError` family.
    def _raise_permission_error(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    _write_accounts_file(path=user_accounts_file, entries=[])
    monkeypatch.setattr(pathlib.Path, "open", _raise_permission_error)
    with pytest.raises(UserAccountsFileSystemError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_undecodable_bytes(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    # Pinning `encoding="utf-8"` removes the locale-drift cause of a decode failure but
    # not this one: the bytes on disk are simply not valid UTF-8. Reported as a defect in
    # the file's contents rather than as a filesystem fault.
    user_accounts_file.write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(UserAccountsFileEncodingError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


# ---------------------------------------------------------------------------
# read_user_accounts_from_user_accounts_file: content level failures
# ---------------------------------------------------------------------------


async def test_read_user_accounts_invalid_json(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    user_accounts_file.write_text("not json {{", encoding="utf-8")
    with pytest.raises(UserAccountsFileJSONError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_top_level_is_not_a_list(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    user_accounts_file.write_text(
        json.dumps({"username": "operator"}), encoding="utf-8"
    )
    with pytest.raises(UserAccountsFileSchemaError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_missing_required_field(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    # The JSON schema this replaced declared `properties` without `required`, so an entry
    # missing `password` passed schema validation and then escaped as a raw
    # `pydantic.ValidationError` from the model construction below it.
    _write_accounts_file(
        path=user_accounts_file,
        entries=[{"username": "operator", "role": "OPERATOR"}],
    )
    with pytest.raises(UserAccountsFileSchemaError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


@pytest.mark.parametrize("field", ["username", "password"])
async def test_read_user_accounts_empty_field(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
    field: str,
):
    entry = {"username": "operator", "password": "password", "role": "OPERATOR"}
    entry[field] = ""
    _write_accounts_file(path=user_accounts_file, entries=[entry])
    with pytest.raises(UserAccountsFileSchemaError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_rejects_unknown_fields(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    _write_accounts_file(
        path=user_accounts_file,
        entries=[
            {
                "username": "operator",
                "password": "password",
                "role": "OPERATOR",
                "unexpected": "value",
            },
        ],
    )
    with pytest.raises(UserAccountsFileSchemaError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_unknown_role(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    # Roles are checked against the authorization service rather than a hardcoded enum,
    # so a role absent from the loaded role permissions is rejected here.
    _write_accounts_file(
        path=user_accounts_file,
        entries=[
            {"username": "operator", "password": "password", "role": "NOT_A_ROLE"}
        ],
    )
    with pytest.raises(InvalidUserAccountRoleError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


async def test_read_user_accounts_conflicts_with_registered_account(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
    )
    _write_accounts_file(
        path=user_accounts_file,
        entries=[{"username": "operator", "password": "other", "role": "ADMIN"}],
    )
    with pytest.raises(UserAccountUsernameAlreadyExistsError):
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )


# ---------------------------------------------------------------------------
# read_user_accounts_from_user_accounts_file: happy paths
# ---------------------------------------------------------------------------


async def test_read_user_accounts_does_not_register_them(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    _write_accounts_file(
        path=user_accounts_file,
        entries=[{"username": "operator", "password": "password", "role": "OPERATOR"}],
    )
    read_user_accounts = await service.read_user_accounts_from_user_accounts_file(
        user_accounts_filepath=user_accounts_file,
    )
    assert len(read_user_accounts) == 1
    assert read_user_accounts[0].username == "operator"
    assert (await service.get_all_user_accounts()) == []


async def test_read_user_accounts_empty_file(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    _write_accounts_file(path=user_accounts_file, entries=[])
    assert (
        await service.read_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )
    ) == []


async def test_read_user_accounts_decodes_utf8_regardless_of_locale(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    user_accounts_file.write_bytes(
        json.dumps(
            [
                {
                    "username": _NON_ASCII_USERNAME,
                    "password": "password",
                    "role": "OPERATOR",
                },
            ],
            ensure_ascii=False,
        ).encode("utf-8"),
    )
    read_user_accounts = await service.read_user_accounts_from_user_accounts_file(
        user_accounts_filepath=user_accounts_file,
    )
    assert read_user_accounts[0].username == _NON_ASCII_USERNAME


# ---------------------------------------------------------------------------
# load_user_accounts_from_user_accounts_file
# ---------------------------------------------------------------------------


async def test_load_user_accounts_registers_them(
    service: UserAccountsService,
    user_accounts_file: pathlib.Path,
):
    _write_accounts_file(
        path=user_accounts_file,
        entries=[
            {"username": "operator", "password": "password", "role": "OPERATOR"},
            {"username": "admin", "password": "password", "role": "ADMIN"},
        ],
    )
    loaded = await service.load_user_accounts_from_user_accounts_file(
        user_accounts_filepath=user_accounts_file,
    )
    assert len(loaded) == 2
    assert {u.username for u in (await service.get_all_user_accounts())} == {
        "operator",
        "admin",
    }


async def test_load_user_accounts_propagates_read_errors(
    service: UserAccountsService,
    tmp_path: pathlib.Path,
):
    with pytest.raises(UserAccountsFileSystemError):
        await service.load_user_accounts_from_user_accounts_file(
            user_accounts_filepath=tmp_path / "missing.json",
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
        role="OPERATOR",
    )
    sessions = [users_service.create_user(user_account=account) for _ in range(2)]
    other_account = await service.create_user_account(
        username="other",
        password="other-password",
        role="ADMIN",
    )
    other_session = users_service.create_user(user_account=other_account)
    updated = await service.update_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
        username="operator-renamed",
        password="new-password",
        role="SPECTATOR",
    )
    for session in sessions:
        assert users_service.has_active_session(user_id=session.user_id)
        assert session.user_account is updated
        assert session.username == "operator-renamed"
        assert session.role == "SPECTATOR"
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
            {"username": "new", "password": "private-password", "role": "ADMIN"},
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
        role="OPERATOR",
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


@pytest.mark.parametrize("operation", ["create", "update", "load"])
async def test_integrity_errors_are_translated(
    service, user_accounts_file, monkeypatch, operation
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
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
                role="ADMIN",
            )
        elif operation == "update":
            await service.update_user_account_by_user_account_id(
                user_account_id=account.user_account_id,
                username="racing",
                password="private-password",
            )
        else:
            _write_accounts_file(
                path=user_accounts_file,
                entries=[
                    {
                        "username": "racing",
                        "password": "private-password",
                        "role": "ADMIN",
                    }
                ],
            )
            await service.load_user_accounts_from_user_accounts_file(
                user_accounts_filepath=user_accounts_file,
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


async def test_file_loading_wraps_database_errors(
    service, user_accounts_file, monkeypatch
):
    _write_accounts_file(
        path=user_accounts_file,
        entries=[
            {"username": "operator", "password": "private-password", "role": "ADMIN"}
        ],
    )
    error = BaseDatabaseError(message="Database unavailable.")
    monkeypatch.setattr(
        service._user_accounts_database,
        "create_user_account",
        AsyncMock(side_effect=error),
    )
    with pytest.raises(UserAccountsDatabaseError) as exc_info:
        await service.load_user_accounts_from_user_accounts_file(
            user_accounts_filepath=user_accounts_file,
        )
    assert exc_info.value.detail == {
        "operation": "create the user account",
        "underlying_error": error.message,
    }
    assert exc_info.value.__cause__ is error


@pytest.mark.parametrize("operation", ["update", "delete"])
async def test_concurrent_delete_is_reported_as_not_found(
    service, users_service, monkeypatch, operation
):
    account = await service.create_user_account(
        username="operator",
        password="password",
        role="OPERATOR",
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
        role="OPERATOR",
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
        role=account.role,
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
        role="ADMIN",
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
            role="SPECTATOR",
        ),
    )
    await asyncio.sleep(0)
    release_first_update.set()

    await asyncio.gather(rename_task, downgrade_task)

    stored = await service.get_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
    )
    assert stored.username == "admin-renamed"
    assert stored.role == "SPECTATOR"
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
        role="OPERATOR",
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
