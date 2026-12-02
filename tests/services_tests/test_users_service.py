import json
import pathlib

import pytest

from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    EmptyUserUsernameError,
    InvalidUserRoleError,
    UserIDNotFoundError,
)
from consortium.server.models.user_account_models import UserAccountModel
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.objects.user_objects import User
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.users_service import UsersService

pytestmark = pytest.mark.anyio


@pytest.fixture
def role_permissions_file(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "role_permissions.json"
    path.write_text(
        json.dumps(
            {
                "ADMIN": [str(UserPermissions.READ_ALL_USERS)],
                "OPERATOR": [str(UserPermissions.READ_OWN_USER)],
            },
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def authorization_service(role_permissions_file: pathlib.Path) -> AuthorizationService:
    service = AuthorizationService(role_permissions_json_file=role_permissions_file)
    service.load_server_role_permissions()
    return service


@pytest.fixture
def users_service(authorization_service: AuthorizationService) -> UsersService:
    return UsersService(
        events_service=EventsService(),
        authorization_service=authorization_service,
        logging_service=LoggingService(),
    )


async def test_create_user_without_account_or_display_name(
    users_service: UsersService,
):
    user = users_service.create_user(username="plugin-user", role="OPERATOR")

    assert user.username == "plugin-user"
    assert user.role == "OPERATOR"
    assert user.user_account is None
    assert user.user_account_id is None
    assert user.display_name == "plugin-user"
    assert users_service.has_active_session(user_id=user.user_id)


async def test_create_user_with_account_and_display_name(
    users_service: UsersService,
):
    account = UserAccountModel(username="alice", password="pw", role="ADMIN")
    user = users_service.create_user(
        user_account=account,
        display_name="Alice Admin",
    )

    assert user.username == "alice"
    assert user.role == "ADMIN"
    assert user.user_account is account
    assert user.user_account_id == account.user_account_id
    assert user.display_name == "Alice Admin"


async def test_account_backed_session_exposes_read_only_properties_and_reflects_account_updates(
    users_service: UsersService,
):
    account = UserAccountModel(username="alice", password="pw", role="ADMIN")
    user = users_service.create_user(user_account=account)

    with pytest.raises(AttributeError):
        user.username = "mutated"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        user.role = "OPERATOR"  # type: ignore[misc]

    account.username = "alice-renamed"
    assert user.username == "alice-renamed"
    assert user.to_json()["username"] == "alice-renamed"
    assert user.to_json()["user_account"] == {
        "user_account_id": str(account.user_account_id),
        "username": "alice-renamed",
    }


def test_create_user_conflicting_or_missing_arguments_raises(
    users_service: UsersService,
):
    account = UserAccountModel(username="alice", password="pw", role="ADMIN")
    with pytest.raises(ValueError):
        users_service.create_user(
            username="alice",
            role="ADMIN",
            user_account=account,
        )
    with pytest.raises(ValueError):
        users_service.create_user()
    with pytest.raises(ValueError):
        users_service.create_user(username="alice")


def test_create_user_empty_username_raises(users_service: UsersService):
    with pytest.raises(EmptyUserUsernameError):
        users_service.create_user(username="", role="ADMIN")


def test_create_user_invalid_role_raises(users_service: UsersService):
    with pytest.raises(InvalidUserRoleError):
        users_service.create_user(username="alice", role="NONEXISTENT")


async def test_get_users_by_user_account_id(users_service: UsersService):
    account = UserAccountModel(username="alice", password="pw", role="ADMIN")
    other_account = UserAccountModel(username="bob", password="pw", role="OPERATOR")
    u1 = users_service.create_user(user_account=account)
    u2 = users_service.create_user(user_account=account)
    users_service.create_user(user_account=other_account)
    users_service.create_user(username="plugin", role="OPERATOR")

    by_uuid = users_service.get_users_by_user_account_id(
        user_account_id=account.user_account_id,
    )
    by_str = users_service.get_users_by_user_account_id(
        user_account_id=str(account.user_account_id),
    )

    assert {u.user_id for u in by_uuid} == {u1.user_id, u2.user_id}
    assert {u.user_id for u in by_str} == {u1.user_id, u2.user_id}


async def test_delete_user_by_user_id(users_service: UsersService):
    user = users_service.create_user(username="alice", role="ADMIN")
    users_service.delete_user_by_user_id(user_id=user.user_id)

    assert not users_service.has_active_session(user_id=user.user_id)
    with pytest.raises(UserIDNotFoundError):
        users_service.get_user_by_user_id(user_id=user.user_id)


async def test_delete_users_by_user_account_id(users_service: UsersService):
    account = UserAccountModel(username="alice", password="pw", role="ADMIN")
    other_account = UserAccountModel(username="bob", password="pw", role="OPERATOR")
    u1 = users_service.create_user(user_account=account)
    u2 = users_service.create_user(user_account=account)
    u_other = users_service.create_user(user_account=other_account)
    u_no_account = users_service.create_user(username="plugin", role="OPERATOR")

    revoked = users_service.delete_users_by_user_account_id(
        user_account_id=account.user_account_id,
    )

    assert {u.user_id for u in revoked} == {u1.user_id, u2.user_id}
    assert not users_service.has_active_session(user_id=u1.user_id)
    assert not users_service.has_active_session(user_id=u2.user_id)
    assert users_service.has_active_session(user_id=u_other.user_id)
    assert users_service.has_active_session(user_id=u_no_account.user_id)


def test_user_to_json_with_and_without_user_account():
    account = UserAccountModel(username="alice", password="pw", role="ADMIN")
    user_with_account = User(user_account=account)
    payload_with = user_with_account.to_json()
    assert payload_with["user_account"] == {
        "user_account_id": str(account.user_account_id),
        "username": "alice",
    }

    user_without_account = User(username="plugin", role="OPERATOR")
    payload_without = user_without_account.to_json()
    assert payload_without["user_account"] is None
