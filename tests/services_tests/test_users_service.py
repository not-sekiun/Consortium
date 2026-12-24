import asyncio
import dataclasses
import datetime
import uuid
from typing import cast

import pytest

from consortium.api.models.enums import EventType
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    EmptyUserUsernameError,
    UserIDNotFoundError,
)
from consortium.server.objects import user_objects
from consortium.server.objects.role_objects import RoleReference
from consortium.server.objects.user_account_objects import UserAccount
from consortium.server.objects.user_objects import User
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.users_service import UsersService
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


ADMIN = RoleReference(role_id=uuid.uuid4(), name="ADMIN", description="")
OPERATOR = RoleReference(role_id=uuid.uuid4(), name="OPERATOR", description="")


@pytest.fixture
def users_service() -> UsersService:
    return UsersService(
        events_service=EventsService(),
        logging_service=LoggingService(),
    )


async def test_create_user_without_account_or_display_name(
    users_service: UsersService,
):
    user = users_service.create_user(username="plugin-user", role=OPERATOR)

    assert user.username == "plugin-user"
    assert user.role == OPERATOR
    assert user.user_account is None
    assert user.user_account_id is None
    assert user.display_name == "plugin-user"
    assert users_service.has_active_session(user_id=user.user_id)


async def test_create_user_with_account_and_display_name(
    users_service: UsersService,
):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    user = users_service.create_user(
        user_account=account,
        display_name="Alice Admin",
    )

    assert user.username == "alice"
    assert user.role == ADMIN
    assert user.user_account is account
    assert user.user_account_id == account.user_account_id
    assert user.display_name == "Alice Admin"


async def test_account_backed_session_exposes_read_only_properties_and_reflects_account_updates(
    users_service: UsersService,
):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    user = users_service.create_user(user_account=account)

    with pytest.raises(AttributeError):
        user.username = "mutated"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        user.role = OPERATOR  # type: ignore[misc]

    # Accounts are immutable records: an update replaces the session's account, as
    # UserAccountsService.update_user_account_by_user_account_id does.
    account = dataclasses.replace(account, username="alice-renamed")
    user.user_account = account
    assert user.username == "alice-renamed"
    assert user.to_json()["username"] == "alice-renamed"
    assert user.to_json()["user_account"] == {
        "user_account_id": str(account.user_account_id),
        "username": "alice-renamed",
    }


def test_create_user_conflicting_or_missing_arguments_raises(
    users_service: UsersService,
):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    with pytest.raises(ValueError):
        users_service.create_user(
            username="alice",
            role=ADMIN,
            user_account=account,
        )
    with pytest.raises(ValueError):
        users_service.create_user()
    with pytest.raises(ValueError):
        users_service.create_user(username="alice")


def test_create_user_empty_username_raises(users_service: UsersService):
    with pytest.raises(EmptyUserUsernameError):
        users_service.create_user(username="", role=ADMIN)


async def test_accountless_session_with_unknown_role_is_created(
    users_service: UsersService,
):
    # Permission checks, not session creation, decide what an unknown role may do.
    role = RoleReference(role_id=uuid.uuid4(), name="GONE", description="")
    assert users_service.create_user(username="alice", role=role).role == role


async def test_get_users_by_user_account_id(users_service: UsersService):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    other_account = UserAccount(
        user_account_id=uuid.uuid4(), username="bob", password_hash="pw", role=OPERATOR
    )
    u1 = users_service.create_user(user_account=account)
    u2 = users_service.create_user(user_account=account)
    users_service.create_user(user_account=other_account)
    users_service.create_user(username="plugin", role=OPERATOR)

    by_uuid = users_service.get_users_by_user_account_id(
        user_account_id=account.user_account_id,
    )
    by_str = users_service.get_users_by_user_account_id(
        user_account_id=str(account.user_account_id),
    )

    assert {u.user_id for u in by_uuid} == {u1.user_id, u2.user_id}
    assert {u.user_id for u in by_str} == {u1.user_id, u2.user_id}


async def test_delete_user_by_user_id(users_service: UsersService):
    user = users_service.create_user(username="alice", role=ADMIN)
    users_service.delete_user_by_user_id(user_id=user.user_id)

    assert not users_service.has_active_session(user_id=user.user_id)
    with pytest.raises(UserIDNotFoundError):
        users_service.get_user_by_user_id(user_id=user.user_id)


async def test_session_ends_once_when_its_token_expires(monkeypatch):
    events_service = RecordingEventsService()
    users_service = UsersService(
        events_service=cast(EventsService, events_service),
        logging_service=LoggingService(),
    )
    lasting_user = users_service.create_user(username="lasting", role=ADMIN)
    monkeypatch.setattr(
        user_objects,
        "JSON_WEB_TOKEN_EXPIRATION_DURATION",
        datetime.timedelta(seconds=0.1),
    )
    expiring_user = users_service.create_user(username="expiring", role=ADMIN)
    # Logged out before it expires, so its expiry must not end it a second time.
    deleted_user = users_service.create_user(username="deleted", role=ADMIN)
    users_service.delete_user_by_user_id(user_id=deleted_user.user_id)
    assert users_service.has_active_session(user_id=expiring_user.user_id)

    loop_errors = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: loop_errors.append(context)
    )
    await asyncio.sleep(0.3)
    await flush_background_tasks()

    assert loop_errors == []
    assert users_service.get_all_users() == [lasting_user]
    assert [
        event.data["user_id"]
        for event in events_service.events_of_type(EventType.USER_LOGGED_OUT)
    ] == [str(deleted_user.user_id), str(expiring_user.user_id)]


async def test_delete_users_by_user_account_id(users_service: UsersService):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    other_account = UserAccount(
        user_account_id=uuid.uuid4(), username="bob", password_hash="pw", role=OPERATOR
    )
    u1 = users_service.create_user(user_account=account)
    u2 = users_service.create_user(user_account=account)
    u_other = users_service.create_user(user_account=other_account)
    u_no_account = users_service.create_user(username="plugin", role=OPERATOR)

    revoked = users_service.delete_users_by_user_account_id(
        user_account_id=account.user_account_id,
    )

    assert {u.user_id for u in revoked} == {u1.user_id, u2.user_id}
    assert not users_service.has_active_session(user_id=u1.user_id)
    assert not users_service.has_active_session(user_id=u2.user_id)
    assert users_service.has_active_session(user_id=u_other.user_id)
    assert users_service.has_active_session(user_id=u_no_account.user_id)


def test_user_to_json_with_and_without_user_account():
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    user_with_account = User(user_account=account)
    payload_with = user_with_account.to_json()
    assert payload_with["user_account"] == {
        "user_account_id": str(account.user_account_id),
        "username": "alice",
    }

    assert payload_with["role"] == ADMIN.to_json()

    user_without_account = User(username="plugin", role=OPERATOR)
    payload_without = user_without_account.to_json()
    assert payload_without["user_account"] is None
