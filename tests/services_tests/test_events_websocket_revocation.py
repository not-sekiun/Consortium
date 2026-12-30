import asyncio
import datetime
import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import WebSocketDisconnect, status

from consortium.api.models.enums import EventType, UserPermissions
from consortium.server.database.database_models import RoleDBModel
from consortium.server.database.engine import create_session_factory
from consortium.server.database.roles_database import RolesDatabase
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.objects.user_objects import User
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.events_service import EventsService
from consortium.server.services.events_websocket_service import (
    EventsWebsocketService,
)
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.services.users_service import UsersService
from tests.database_helpers import create_in_memory_test_engine


class FakeWebSocket:
    """Minimal async WebSocket stand-in whose receive blocks until queued or woken."""

    def __init__(
        self,
        close_error: Exception | None = None,
        close_gate: asyncio.Event | None = None,
    ):
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.sent_json: list[Any] = []
        self.closed_codes: list[int] = []
        self.close_error = close_error
        self.close_gate = close_gate
        self.receive_started = asyncio.Event()
        self.close_started = asyncio.Event()
        self._sent_event = asyncio.Event()

    async def receive(self) -> dict[str, Any]:
        self.receive_started.set()
        return await self.incoming.get()

    async def receive_json(self) -> Any:
        message = await self.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(code=message.get("code", 1000))
        if message["type"] != "websocket.receive":
            raise KeyError("text")
        text = message.get("text")
        if text is None:
            raise KeyError("text")
        return json.loads(text)

    async def send_text(self, data: str) -> None:
        self.sent_json.append(json.loads(data))
        self._sent_event.set()

    async def wait_for_sent_count(self, count: int, timeout: float = 2.0) -> None:
        async def _wait() -> None:
            while len(self.sent_json) < count:
                self._sent_event.clear()
                await self._sent_event.wait()

        await asyncio.wait_for(_wait(), timeout=timeout)

    async def close(self, code: int = 1000) -> None:
        self.close_started.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        if self.close_error is not None:
            raise self.close_error
        self.closed_codes.append(code)

    async def push_json(self, payload: Any) -> None:
        await self.incoming.put(
            {"type": "websocket.receive", "text": json.dumps(payload)}
        )

    async def push_text(self, text: str) -> None:
        await self.incoming.put({"type": "websocket.receive", "text": text})

    async def push_disconnect(self, code: int = 1000) -> None:
        await self.incoming.put({"type": "websocket.disconnect", "code": code})


ADMIN_ID = uuid.uuid4()
OPERATOR_ID = uuid.uuid4()
SPECTATOR_ID = uuid.uuid4()
OPERATOR_PERMISSIONS = [
    UserPermissions.USE_EVENTS_WEBSOCKET,
    UserPermissions.READ_OWN_USER,
    UserPermissions.READ_LISTENER,
]


@pytest.fixture
async def stack():
    engine = await create_in_memory_test_engine()
    session_factory = create_session_factory(engine=engine)
    async with session_factory.begin() as session:
        session.add_all(
            RoleDBModel(
                role_id=role_id,
                name=name,
                description="",
                permissions=[str(permission) for permission in permissions],
            )
            for role_id, name, permissions in [
                (
                    ADMIN_ID,
                    "ADMIN",
                    [
                        UserPermissions.USE_EVENTS_WEBSOCKET,
                        UserPermissions.READ_ALL_USERS,
                        UserPermissions.READ_LISTENER,
                    ],
                ),
                (OPERATOR_ID, "OPERATOR", OPERATOR_PERMISSIONS),
                (SPECTATOR_ID, "SPECTATOR", [UserPermissions.READ_OWN_USER]),
            ]
        )

    events_service = EventsService()
    logging_service = LoggingService()
    users_service = UsersService(
        events_service=events_service,
        logging_service=logging_service,
        session_lifetime=datetime.timedelta(hours=24),
    )
    authorization_service = AuthorizationService(
        users_service=users_service,
        roles_database=RolesDatabase(session_factory=session_factory),
    )
    await authorization_service.load_roles()
    events_websocket_service = EventsWebsocketService(
        events_service=events_service,
        users_service=users_service,
        authorization_service=authorization_service,
    )
    user_accounts_service = UserAccountsService(
        users_service=users_service,
        logging_service=logging_service,
        user_accounts_database=UserAccountsDatabase(session_factory=session_factory),
    )
    yield SimpleNamespace(
        events=events_service,
        authorization=authorization_service,
        accounts=user_accounts_service,
        users=users_service,
        websockets=events_websocket_service,
    )
    await engine.dispose()


def _attach_session(users_service: UsersService, user_account) -> User:
    return users_service.create(user_account=user_account)


async def _open_and_subscribe(
    ws_service: EventsWebsocketService,
    user: User,
    ws: FakeWebSocket,
    event_type: EventType = EventType.LISTENER_CREATED,
) -> asyncio.Task:
    task = asyncio.create_task(ws_service.handle_connection(websocket=ws, user=user))
    await asyncio.wait_for(ws.receive_started.wait(), timeout=2.0)
    await ws.push_json({"action": "subscribe", "events": [str(event_type)]})
    await ws.wait_for_sent_count(1)
    assert ws.sent_json[-1]["success"] is True
    return task


@pytest.mark.anyio
async def test_event_send_blocks_revoked_session_drops_subscriptions_and_wakes_receive(
    stack,
):
    events_service = stack.events
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    target_account = await accounts_service.create(
        username="victim", password="pw", role_id=OPERATOR_ID
    )
    other_account = await accounts_service.create(
        username="survivor", password="pw", role_id=OPERATOR_ID
    )
    target_user = _attach_session(users_service, target_account)
    other_user = _attach_session(users_service, other_account)

    target_ws = FakeWebSocket()
    other_ws = FakeWebSocket()
    target_task = await _open_and_subscribe(ws_service, target_user, target_ws)
    other_task = await _open_and_subscribe(ws_service, other_user, other_ws)

    # Deleting the account invalidates target_user's session without preemptively
    # closing the websocket; the next event send detects it before sending.
    await accounts_service.delete(user_account_id=target_account.user_account_id)
    assert not users_service.has_active_session(target_user.user_id)
    assert target_ws.closed_codes == []

    other_sent_before = len(other_ws.sent_json)
    await events_service.trigger(
        event_type=EventType.LISTENER_CREATED,
        message="must not reach victim",
        data={},
    )
    # Idle receive loop must be woken and exit cleanly without a client disconnect.
    await asyncio.wait_for(target_task, timeout=2.0)
    await other_ws.wait_for_sent_count(other_sent_before + 1)

    assert target_ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert all(msg.get("type") != "event" for msg in target_ws.sent_json)
    assert other_ws.sent_json[-1]["type"] == "event"
    assert other_ws.sent_json[-1]["message"] == "must not reach victim"
    assert other_ws.closed_codes == []
    assert len(events_service.get_handlers(EventType.LISTENER_CREATED)) == 1

    await other_ws.push_disconnect()
    await asyncio.wait_for(other_task, timeout=2.0)


@pytest.mark.anyio
async def test_receive_blocks_logged_out_session_before_handling_or_replying(
    stack,
):
    events_service = stack.events
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    account = await accounts_service.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(users_service, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(ws_service, user, ws, EventType.LISTENER_CREATED)
    responses_before = len(ws.sent_json)

    users_service.delete(user.user_id)
    await ws.push_json(
        {"action": "subscribe", "events": [str(EventType.ASSET_CREATED)]}
    )
    await asyncio.wait_for(task, timeout=2.0)

    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert len(ws.sent_json) == responses_before
    assert events_service.get_handlers(EventType.LISTENER_CREATED) == []
    assert events_service.get_handlers(EventType.ASSET_CREATED) == []


@pytest.mark.anyio
async def test_role_change_invalidates_socket_while_non_role_updates_keep_it_alive(
    stack,
):
    events_service = stack.events
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    account = await accounts_service.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(users_service, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(ws_service, user, ws)

    # Non-role updates and no-op role updates leave the live session and socket valid.
    await accounts_service.update(
        user_account_id=account.user_account_id,
        username="op1-renamed",
        role_id=OPERATOR_ID,
    )
    sent_before = len(ws.sent_json)
    await events_service.trigger(
        event_type=EventType.LISTENER_CREATED,
        message="still authorized",
        data={},
    )
    await ws.wait_for_sent_count(sent_before + 1)
    assert ws.sent_json[-1]["type"] == "event"
    assert ws.closed_codes == []
    assert not task.done()

    # Changing the account's role updates live sessions; the next send
    # closes the socket because SPECTATOR lacks USE_EVENTS_WEBSOCKET.
    await accounts_service.update(
        user_account_id=account.user_account_id,
        role_id=SPECTATOR_ID,
    )
    await events_service.trigger(
        event_type=EventType.LISTENER_CREATED,
        message="must be blocked",
        data={},
    )
    await asyncio.wait_for(task, timeout=2.0)

    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert ws.sent_json[-1]["message"] == "still authorized"


@pytest.mark.anyio
async def test_permission_removal_update_and_role_delete_close_on_send_or_receive(
    stack,
):
    events_service = stack.events
    auth_service = stack.authorization
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    admin_account = await accounts_service.create(
        username="adm", password="pw", role_id=ADMIN_ID
    )
    op_account = await accounts_service.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )

    admin_user = _attach_session(users_service, admin_account)
    admin_ws = FakeWebSocket()
    admin_task = await _open_and_subscribe(ws_service, admin_user, admin_ws)

    # 1) Removing USE_EVENTS_WEBSOCKET closes OPERATOR on next event send without
    # delivering the event; ADMIN keeps receiving.
    op_user_1 = _attach_session(users_service, op_account)
    op_ws_1 = FakeWebSocket()
    op_task_1 = await _open_and_subscribe(ws_service, op_user_1, op_ws_1)

    await auth_service.update_role(
        role_id=OPERATOR_ID, permissions=[UserPermissions.READ_OWN_USER]
    )
    admin_sent_before = len(admin_ws.sent_json)
    await events_service.trigger(
        event_type=EventType.LISTENER_CREATED,
        message="after perm removal",
        data={},
    )
    await asyncio.wait_for(op_task_1, timeout=2.0)
    await admin_ws.wait_for_sent_count(admin_sent_before + 1)

    assert op_ws_1.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert all(msg.get("type") != "event" for msg in op_ws_1.sent_json)
    assert admin_ws.sent_json[-1]["message"] == "after perm removal"
    assert admin_ws.closed_codes == []

    # 2) Removing the permission closes a socket on its next received action.
    await auth_service.update_role(
        role_id=OPERATOR_ID, permissions=OPERATOR_PERMISSIONS
    )
    op_user_2 = _attach_session(users_service, op_account)
    op_ws_2 = FakeWebSocket()
    op_task_2 = await _open_and_subscribe(ws_service, op_user_2, op_ws_2)
    responses_before = len(op_ws_2.sent_json)

    await auth_service.update_role(
        role_id=OPERATOR_ID, permissions=[UserPermissions.READ_OWN_USER]
    )
    await op_ws_2.push_json({"action": "get_all_events"})
    await asyncio.wait_for(op_task_2, timeout=2.0)

    assert op_ws_2.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert len(op_ws_2.sent_json) == responses_before

    # 3) Deleting a role closes an accountless session holding it on the next event
    # send while ADMIN stays open. Accounts cannot hold a deleted role.
    temporary_role = await auth_service.create_role(
        name="TEMPORARY", description="", permissions=OPERATOR_PERMISSIONS
    )
    op_user_3 = users_service.create(
        username="plugin-user", role=temporary_role.to_reference()
    )
    op_ws_3 = FakeWebSocket()
    op_task_3 = await _open_and_subscribe(ws_service, op_user_3, op_ws_3)

    await auth_service.delete_role(role_id=temporary_role.role_id)
    admin_sent_before = len(admin_ws.sent_json)
    await events_service.trigger(
        event_type=EventType.LISTENER_CREATED,
        message="after role delete",
        data={},
    )
    await asyncio.wait_for(op_task_3, timeout=2.0)
    await admin_ws.wait_for_sent_count(admin_sent_before + 1)

    assert op_ws_3.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert all(msg.get("type") != "event" for msg in op_ws_3.sent_json)
    assert admin_ws.sent_json[-1]["message"] == "after role delete"

    await admin_ws.push_disconnect()
    await asyncio.wait_for(admin_task, timeout=2.0)


@pytest.mark.anyio
async def test_handshake_race_rejects_session_revoked_before_serving(
    stack,
):
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    account = await accounts_service.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(users_service, account)

    # Simulate revocation landing after auth passed, during `await websocket.accept()`.
    await accounts_service.delete(user_account_id=account.user_account_id)

    ws = FakeWebSocket()
    await ws_service.handle_connection(websocket=ws, user=user)

    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert not ws.receive_started.is_set()


@pytest.mark.anyio
async def test_failing_close_on_revoked_socket_does_not_disrupt_event_delivery(
    stack,
):
    events_service = stack.events
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    revoked_account = await accounts_service.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    healthy_account = await accounts_service.create(
        username="op2", password="pw", role_id=OPERATOR_ID
    )
    revoked_user = _attach_session(users_service, revoked_account)
    healthy_user = _attach_session(users_service, healthy_account)

    failing_ws = FakeWebSocket(close_error=RuntimeError("transport broken"))
    healthy_ws = FakeWebSocket()
    task_1 = await _open_and_subscribe(ws_service, revoked_user, failing_ws)
    task_2 = await _open_and_subscribe(ws_service, healthy_user, healthy_ws)

    await accounts_service.delete(user_account_id=revoked_account.user_account_id)

    # Triggering an event must cleanly handle the failing close without raising and
    # still deliver to the healthy socket.
    healthy_sent_before = len(healthy_ws.sent_json)
    await events_service.trigger(
        event_type=EventType.LISTENER_CREATED,
        message="delivered to healthy",
        data={},
    )
    await asyncio.wait_for(task_1, timeout=2.0)
    await healthy_ws.wait_for_sent_count(healthy_sent_before + 1)

    assert failing_ws.close_started.is_set()
    assert all(msg.get("type") != "event" for msg in failing_ws.sent_json)
    assert healthy_ws.sent_json[-1]["message"] == "delivered to healthy"
    assert len(events_service.get_handlers(EventType.LISTENER_CREATED)) == 1

    await healthy_ws.push_disconnect()
    await asyncio.wait_for(task_2, timeout=2.0)


@pytest.mark.anyio
async def test_parent_cancellation_propagates_and_cleans_up_subscriptions(
    stack,
):
    events_service = stack.events
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    account = await accounts_service.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(users_service, account)
    ws = FakeWebSocket()
    conn_task = await _open_and_subscribe(
        ws_service=ws_service,
        user=user,
        ws=ws,
        event_type=EventType.LISTENER_CREATED,
    )

    conn_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(conn_task, timeout=2.0)

    assert events_service.get_handlers(EventType.LISTENER_CREATED) == []


@pytest.mark.anyio
async def test_event_publisher_does_not_block_on_slow_revoked_socket_close(
    stack,
):
    events_service = stack.events
    accounts_service = stack.accounts
    users_service = stack.users
    ws_service = stack.websockets

    account = await accounts_service.create(
        username="op1",
        password="pw",
        role_id=OPERATOR_ID,
    )
    user = _attach_session(users_service=users_service, user_account=account)

    release_close = asyncio.Event()
    ws = FakeWebSocket(close_gate=release_close)
    conn_task = await _open_and_subscribe(
        ws_service=ws_service,
        user=user,
        ws=ws,
        event_type=EventType.LISTENER_CREATED,
    )

    await accounts_service.delete(
        user_account_id=account.user_account_id,
    )

    # Event publication returns immediately without waiting for `ws.close()`, and
    # the connection task owns closing and stays alive until `ws.close()` finishes.
    await asyncio.wait_for(
        events_service.trigger(
            event_type=EventType.LISTENER_CREATED,
            message="revoked",
            data={},
        ),
        timeout=0.5,
    )
    await asyncio.wait_for(ws.close_started.wait(), timeout=2.0)
    assert not conn_task.done()
    assert all(msg.get("type") != "event" for msg in ws.sent_json)
    assert (
        events_service.get_handlers(
            event_type=EventType.LISTENER_CREATED,
        )
        == []
    )

    release_close.set()
    await asyncio.wait_for(conn_task, timeout=2.0)
    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]


@pytest.mark.anyio
async def test_losing_an_events_permission_withholds_it_and_keeps_the_connection(stack):
    account = await stack.accounts.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(stack.users, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(stack.websockets, user, ws)
    await ws.push_json({"action": "subscribe", "events": ["SERVER_STOPPING"]})
    await ws.wait_for_sent_count(2)

    await stack.authorization.update_role(
        role_id=OPERATOR_ID, permissions=[UserPermissions.USE_EVENTS_WEBSOCKET]
    )
    await stack.events.trigger(
        event_type=EventType.LISTENER_CREATED, message="withheld", data={}
    )
    await stack.events.trigger(
        event_type=EventType.SERVER_STOPPING, message="needs nothing", data={}
    )
    await ws.wait_for_sent_count(3)

    await stack.authorization.update_role(
        role_id=OPERATOR_ID, permissions=OPERATOR_PERMISSIONS
    )
    await stack.events.trigger(
        event_type=EventType.LISTENER_CREATED, message="allowed again", data={}
    )
    await ws.wait_for_sent_count(4)

    assert [frame["message"] for frame in ws.sent_json[2:]] == [
        "needs nothing",
        "allowed again",
    ]
    assert ws.closed_codes == []

    await ws.push_disconnect()
    await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("permission", "prefixes"),
    [
        (UserPermissions.READ_OWN_USER, ()),
        (UserPermissions.READ_LISTENER, ("LISTENER_",)),
        (UserPermissions.READ_AGENT_GENERATOR, ("AGENT_GENERATOR_",)),
        (
            UserPermissions.READ_AGENT,
            (
                "AGENT_REGISTERED",
                "AGENT_CHECKED_IN",
                "AGENT_UPDATED",
                "AGENT_DEREGISTERED",
                "AGENT_DELETED",
            ),
        ),
        (UserPermissions.READ_TASK, ("AGENT_TASKED", "TASK_")),
        (UserPermissions.USE_CHANNELS_WEBSOCKET, ("CHANNEL_",)),
        (UserPermissions.READ_USER, ("USER_",)),
        (UserPermissions.READ_PAYLOAD, ("PAYLOAD_",)),
        (UserPermissions.READ_ASSET, ("ASSET_",)),
        (UserPermissions.READ_ARTIFACT, ("ARTIFACT_",)),
        (UserPermissions.READ_CREDENTIAL, ("CREDENTIAL_", "CREDENTIALS_")),
        (UserPermissions.READ_STAGE, ("STAGE_",)),
        (UserPermissions.READ_ENCRYPTION_KEY, ("ENCRYPTION_KEY_",)),
        (UserPermissions.READ_ENCRYPTION_PROFILE, ("ENCRYPTION_PROFILE_",)),
    ],
)
async def test_each_permission_allows_only_the_events_of_its_objects(
    stack, permission, prefixes
):
    role = await stack.authorization.create_role(
        name="LIMITED",
        description="",
        permissions=[UserPermissions.USE_EVENTS_WEBSOCKET, permission],
    )
    user = stack.users.create(username="limited", role=role.to_reference())
    ws = FakeWebSocket()
    task = asyncio.create_task(
        stack.websockets.handle_connection(websocket=ws, user=user)
    )

    await ws.push_json({"action": "subscribe", "events": list(EventType)})
    await ws.push_json({"action": "get_subscribed_events"})
    await ws.wait_for_sent_count(2)
    rejection, subscribed = ws.sent_json

    assert {error["code"] for error in rejection["errors"]} == {
        "FORBIDDEN_EVENT_TYPE_ERROR"
    }
    forbidden = {error["detail"]["event"] for error in rejection["errors"]}
    assert set(EventType) - forbidden == {
        event
        for event in EventType
        # Any session can subscribe to `USER_UPDATED`, for the changes to itself.
        if event.startswith(("SERVER_", "USER_UPDATED", *prefixes))
    }
    # One forbidden event rejects the whole command.
    assert subscribed["data"] == []

    await ws.push_disconnect()
    await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.anyio
async def test_a_session_always_hears_of_its_own_changes_and_others_need_permission(
    stack,
):
    spectated = await stack.accounts.create(
        username="spectated", password="pw", role_id=OPERATOR_ID
    )
    reader_role = await stack.authorization.create_role(
        name="READER",
        description="",
        permissions=[UserPermissions.USE_EVENTS_WEBSOCKET, UserPermissions.READ_USER],
    )
    own_user = _attach_session(stack.users, spectated)
    other_user = stack.users.create(username="other", role=own_user.role)
    reader = stack.users.create(username="reader", role=reader_role.to_reference())
    sockets = {user.user_id: FakeWebSocket() for user in (own_user, other_user, reader)}
    tasks = [
        await _open_and_subscribe(
            stack.websockets, user, sockets[user.user_id], EventType.USER_UPDATED
        )
        for user in (own_user, other_user, reader)
    ]

    stack.users.update(user_id=own_user.user_id, display_name="renamed")
    await stack.accounts.update(
        user_account_id=spectated.user_account_id, username="renamed"
    )
    # Reaches both sessions of the role.
    await stack.authorization.update_role(
        role_id=OPERATOR_ID, permissions=[UserPermissions.USE_EVENTS_WEBSOCKET]
    )

    def updated_users(user):
        return [
            frame["data"]["user_id"]
            for frame in sockets[user.user_id].sent_json
            if frame["type"] == "event"
        ]

    # Each socket also got the response to its subscription.
    await sockets[reader.user_id].wait_for_sent_count(5)
    await sockets[own_user.user_id].wait_for_sent_count(4)
    await sockets[other_user.user_id].wait_for_sent_count(2)
    own_id, other_id = str(own_user.user_id), str(other_user.user_id)
    assert updated_users(own_user) == [own_id] * 3
    assert updated_users(other_user) == [other_id]
    assert sorted(updated_users(reader)) == sorted([own_id] * 3 + [other_id])

    for user in (own_user, other_user, reader):
        await sockets[user.user_id].push_disconnect()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=2.0)


@pytest.mark.anyio
async def test_changes_that_leave_a_session_as_it_was_are_not_sent(stack):
    account = await stack.accounts.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(stack.users, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(stack.websockets, user, ws, EventType.USER_UPDATED)

    stack.users.update(user_id=user.user_id, display_name=user.display_name)
    await stack.accounts.update(
        user_account_id=account.user_account_id,
        username="op1",
        password="new-password",
        role_id=OPERATOR_ID,
    )
    await stack.authorization.update_role(
        role_id=SPECTATOR_ID, permissions=OPERATOR_PERMISSIONS
    )
    await stack.events.trigger(
        event_type=EventType.USER_UPDATED,
        message="last",
        data={"user_id": str(user.user_id)},
    )

    await ws.wait_for_sent_count(2)
    assert [frame["message"] for frame in ws.sent_json[1:]] == ["last"]
    await ws.push_disconnect()
    await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["role edited", "account moved"])
async def test_losing_the_events_websocket_closes_an_idle_connection(stack, change):
    account = await stack.accounts.create(
        username="op1", password="pw", role_id=OPERATOR_ID
    )
    user = _attach_session(stack.users, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(stack.websockets, user, ws, EventType.USER_UPDATED)

    if change == "role edited":
        await stack.authorization.update_role(
            role_id=OPERATOR_ID, permissions=[UserPermissions.READ_OWN_USER]
        )
    else:
        await stack.accounts.update(
            user_account_id=account.user_account_id, role_id=SPECTATOR_ID
        )

    await asyncio.wait_for(task, timeout=2.0)
    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert all(frame["type"] != "event" for frame in ws.sent_json)
