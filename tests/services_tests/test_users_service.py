import asyncio
import dataclasses
import datetime
import uuid
from typing import cast

import pytest

from consortium.api.models.enums import EventType
from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.service_exceptions.users_service_exceptions import (
    EmptyUserUsernameError,
    UserIDNotFoundError,
)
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
        session_lifetime=datetime.timedelta(hours=24),
    )


async def test_create_user_without_account_or_display_name(
    users_service: UsersService,
):
    user = users_service.create(username="plugin-user", role=OPERATOR)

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
    user = users_service.create(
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
    user = users_service.create(user_account=account)

    with pytest.raises(AttributeError):
        user.username = "mutated"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        user.role = OPERATOR  # type: ignore[misc]

    # Accounts are immutable records: an update replaces the session's account, as
    # UserAccountsService.update does.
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
        users_service.create(
            username="alice",
            role=ADMIN,
            user_account=account,
        )
    with pytest.raises(ValueError):
        users_service.create()
    with pytest.raises(ValueError):
        users_service.create(username="alice")


def test_create_user_empty_username_raises(users_service: UsersService):
    with pytest.raises(EmptyUserUsernameError):
        users_service.create(username="", role=ADMIN)


async def test_accountless_session_with_unknown_role_is_created(
    users_service: UsersService,
):
    # Permission checks, not session creation, decide what an unknown role may do.
    role = RoleReference(role_id=uuid.uuid4(), name="GONE", description="")
    assert users_service.create(username="alice", role=role).role == role


async def test_get_users_by_user_account_id(users_service: UsersService):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="alice", password_hash="pw", role=ADMIN
    )
    other_account = UserAccount(
        user_account_id=uuid.uuid4(), username="bob", password_hash="pw", role=OPERATOR
    )
    u1 = users_service.create(user_account=account)
    u2 = users_service.create(user_account=account)
    users_service.create(user_account=other_account)
    users_service.create(username="plugin", role=OPERATOR)

    by_uuid = users_service.get_all_by_user_account_id(
        user_account_id=account.user_account_id,
    )
    by_str = users_service.get_all_by_user_account_id(
        user_account_id=str(account.user_account_id),
    )

    assert {u.user_id for u in by_uuid} == {u1.user_id, u2.user_id}
    assert {u.user_id for u in by_str} == {u1.user_id, u2.user_id}


async def test_delete_user_by_user_id(users_service: UsersService):
    user = users_service.create(username="alice", role=ADMIN)
    users_service.delete(user_id=user.user_id)

    assert not users_service.has_active_session(user_id=user.user_id)
    with pytest.raises(UserIDNotFoundError):
        users_service.get(user_id=user.user_id)


async def test_session_ends_once_when_its_token_expires():
    events_service = RecordingEventsService()
    users_service = UsersService(
        events_service=cast(EventsService, events_service),
        logging_service=LoggingService(),
        session_lifetime=datetime.timedelta(seconds=0.1),
    )
    expiring_user = users_service.create(username="expiring", role=ADMIN)
    # Logged out before it expires, so its expiry must not end it a second time.
    deleted_user = users_service.create(username="deleted", role=ADMIN)
    users_service.delete(user_id=deleted_user.user_id)
    assert users_service.has_active_session(user_id=expiring_user.user_id)

    loop_errors = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: loop_errors.append(context)
    )
    await asyncio.sleep(0.3)
    await flush_background_tasks()

    assert loop_errors == []
    assert users_service.get_all() == []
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
    u1 = users_service.create(user_account=account)
    u2 = users_service.create(user_account=account)
    u_other = users_service.create(user_account=other_account)
    u_no_account = users_service.create(username="plugin", role=OPERATOR)

    revoked = users_service.delete_all_by_user_account_id(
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
    user_with_account = User(
        session_lifetime=datetime.timedelta(hours=24), user_account=account
    )
    payload_with = user_with_account.to_json()
    assert payload_with["user_account"] == {
        "user_account_id": str(account.user_account_id),
        "username": "alice",
    }

    assert payload_with["role"] == ADMIN.to_json()

    user_without_account = User(
        session_lifetime=datetime.timedelta(hours=24), username="plugin", role=OPERATOR
    )
    payload_without = user_without_account.to_json()
    assert payload_without["user_account"] is None


async def test_user_list_filters_searches_and_sorts_by_its_fields(
    users_service: UsersService,
):
    account = UserAccount(
        user_account_id=uuid.uuid4(), username="zulu", password_hash="pw", role=ADMIN
    )
    first = users_service.create(user_account=account, display_name="First")
    second = users_service.create(
        username="alpha", role=OPERATOR, display_name="Second"
    )

    def listed(**filters):
        return [user.user_id for user in users_service.get_all(**filters)]

    both = [first.user_id, second.user_id]
    for filters, expected in (
        ({}, both),
        ({"user_account_id": str(account.user_account_id).upper()}, [first.user_id]),
        # Not even the session without an account.
        ({"user_account_id": "not-a-uuid"}, []),
        ({"search": "ZUL"}, [first.user_id]),
        ({"search": "second"}, [second.user_id]),
        ({"sort": "-datetime_connected"}, both[::-1]),
        ({"sort": "username"}, both[::-1]),
        ({"ids": [second.user_id]}, [second.user_id]),
        ({"id_prefix": str(first.user_id)}, [first.user_id]),
        ({"limit": 1, "offset": 1}, [second.user_id]),
    ):
        assert listed(**filters) == expected, filters
