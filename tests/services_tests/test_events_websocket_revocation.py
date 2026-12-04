import asyncio
import json
import pathlib
from typing import Any

import pytest
from fastapi import WebSocketDisconnect, status

from consortium.framework.event_hooks.event_type import EventType
from consortium.server.database.engine import create_session_factory
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.objects.user_account_objects import UserPermissions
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

    async def send_json(self, data: Any) -> None:
        self.sent_json.append(data)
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


@pytest.fixture
async def stack(tmp_path: pathlib.Path):
    role_file = tmp_path / "role_permissions.json"
    role_file.write_text(
        json.dumps(
            {
                "ADMIN": [
                    str(UserPermissions.USE_EVENTS_WEBSOCKET),
                    str(UserPermissions.READ_ALL_USERS),
                ],
                "OPERATOR": [
                    str(UserPermissions.USE_EVENTS_WEBSOCKET),
                    str(UserPermissions.READ_OWN_USER),
                ],
                "SPECTATOR": [str(UserPermissions.READ_OWN_USER)],
            }
        ),
        encoding="utf-8",
    )

    events_service = EventsService()
    logging_service = LoggingService()
    authorization_service = AuthorizationService(role_permissions_json_file=role_file)
    authorization_service.load_server_role_permissions()
    users_service = UsersService(
        events_service=events_service,
        authorization_service=authorization_service,
        logging_service=logging_service,
    )
    events_websocket_service = EventsWebsocketService(
        events_service=events_service,
        users_service=users_service,
        authorization_service=authorization_service,
    )
    engine = await create_in_memory_test_engine()
    user_accounts_service = UserAccountsService(
        authorization_service=authorization_service,
        users_service=users_service,
        logging_service=logging_service,
        user_accounts_database=UserAccountsDatabase(
            session_factory=create_session_factory(engine=engine)
        ),
    )
    yield (
        events_service,
        authorization_service,
        user_accounts_service,
        users_service,
        events_websocket_service,
    )
    await engine.dispose()


def _attach_session(users_service: UsersService, user_account) -> User:
    user = User(
        user_account=user_account,
    )
    users_service._users[str(user.user_id)] = user
    return user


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
    (
        events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    target_account = await accounts_service.create_user_account(
        username="victim", password="pw", role="OPERATOR"
    )
    other_account = await accounts_service.create_user_account(
        username="survivor", password="pw", role="OPERATOR"
    )
    target_user = _attach_session(users_service, target_account)
    other_user = _attach_session(users_service, other_account)

    target_ws = FakeWebSocket()
    other_ws = FakeWebSocket()
    target_task = await _open_and_subscribe(ws_service, target_user, target_ws)
    other_task = await _open_and_subscribe(ws_service, other_user, other_ws)

    # Deleting the account invalidates target_user's session without preemptively
    # closing the websocket; the next event send detects it before sending.
    await accounts_service.delete_user_account_by_user_account_id(
        user_account_id=target_account.user_account_id
    )
    assert not users_service.has_active_session(target_user.user_id)
    assert target_ws.closed_codes == []

    other_sent_before = len(other_ws.sent_json)
    await events_service.trigger_event(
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
    assert (
        len(
            events_service.get_registered_event_handlers_from_event_type(
                EventType.LISTENER_CREATED
            )
        )
        == 1
    )

    await other_ws.push_disconnect()
    await asyncio.wait_for(other_task, timeout=2.0)


@pytest.mark.anyio
async def test_receive_blocks_logged_out_session_before_handling_or_replying(
    stack,
):
    (
        events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    account = await accounts_service.create_user_account(
        username="op1", password="pw", role="OPERATOR"
    )
    user = _attach_session(users_service, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(ws_service, user, ws, EventType.LISTENER_CREATED)
    responses_before = len(ws.sent_json)

    users_service.delete_user_by_user_id(user.user_id)
    await ws.push_json(
        {"action": "subscribe", "events": [str(EventType.ASSET_CREATED)]}
    )
    await asyncio.wait_for(task, timeout=2.0)

    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert len(ws.sent_json) == responses_before
    assert (
        events_service.get_registered_event_handlers_from_event_type(
            EventType.LISTENER_CREATED
        )
        == []
    )
    assert (
        events_service.get_registered_event_handlers_from_event_type(
            EventType.ASSET_CREATED
        )
        == []
    )


@pytest.mark.anyio
async def test_role_change_invalidates_socket_while_non_role_updates_keep_it_alive(
    stack,
):
    (
        events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    account = await accounts_service.create_user_account(
        username="op1", password="pw", role="OPERATOR"
    )
    user = _attach_session(users_service, account)
    ws = FakeWebSocket()
    task = await _open_and_subscribe(ws_service, user, ws)

    # Non-role updates and no-op role updates leave the live session and socket valid.
    await accounts_service.update_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
        username="op1-renamed",
        role="OPERATOR",
    )
    sent_before = len(ws.sent_json)
    await events_service.trigger_event(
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
    await accounts_service.update_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
        role="SPECTATOR",
    )
    await events_service.trigger_event(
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
    (
        events_service,
        auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    admin_account = await accounts_service.create_user_account(
        username="adm", password="pw", role="ADMIN"
    )
    op_account = await accounts_service.create_user_account(
        username="op1", password="pw", role="OPERATOR"
    )

    admin_user = _attach_session(users_service, admin_account)
    admin_ws = FakeWebSocket()
    admin_task = await _open_and_subscribe(ws_service, admin_user, admin_ws)

    # 1) Removing USE_EVENTS_WEBSOCKET closes OPERATOR on next event send without
    # delivering the event; ADMIN keeps receiving.
    op_user_1 = _attach_session(users_service, op_account)
    op_ws_1 = FakeWebSocket()
    op_task_1 = await _open_and_subscribe(ws_service, op_user_1, op_ws_1)

    auth_service.remove_permission_from_role(
        "OPERATOR", str(UserPermissions.USE_EVENTS_WEBSOCKET)
    )
    admin_sent_before = len(admin_ws.sent_json)
    await events_service.trigger_event(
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

    # 2) Replacing permissions via update_role_permissions closes on next receive.
    auth_service.add_permission_to_role(
        "OPERATOR", str(UserPermissions.USE_EVENTS_WEBSOCKET)
    )
    op_user_2 = _attach_session(users_service, op_account)
    op_ws_2 = FakeWebSocket()
    op_task_2 = await _open_and_subscribe(ws_service, op_user_2, op_ws_2)
    responses_before = len(op_ws_2.sent_json)

    auth_service.update_role_permissions(
        "OPERATOR", {str(UserPermissions.READ_OWN_USER)}
    )
    await op_ws_2.push_json({"action": "get_all_events"})
    await asyncio.wait_for(op_task_2, timeout=2.0)

    assert op_ws_2.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert len(op_ws_2.sent_json) == responses_before

    # 3) Deleting the role closes OPERATOR on next event send while ADMIN stays open.
    auth_service.add_permission_to_role(
        "OPERATOR", str(UserPermissions.USE_EVENTS_WEBSOCKET)
    )
    op_user_3 = _attach_session(users_service, op_account)
    op_ws_3 = FakeWebSocket()
    op_task_3 = await _open_and_subscribe(ws_service, op_user_3, op_ws_3)

    auth_service.delete_role("OPERATOR")
    admin_sent_before = len(admin_ws.sent_json)
    await events_service.trigger_event(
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
    (
        _events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    account = await accounts_service.create_user_account(
        username="op1", password="pw", role="OPERATOR"
    )
    user = _attach_session(users_service, account)

    # Simulate revocation landing after auth passed, during `await websocket.accept()`.
    await accounts_service.delete_user_account_by_user_account_id(
        user_account_id=account.user_account_id
    )

    ws = FakeWebSocket()
    await ws_service.handle_connection(websocket=ws, user=user)

    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
    assert not ws.receive_started.is_set()


@pytest.mark.anyio
async def test_failing_close_on_revoked_socket_does_not_disrupt_event_delivery(
    stack,
):
    (
        events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    revoked_account = await accounts_service.create_user_account(
        username="op1", password="pw", role="OPERATOR"
    )
    healthy_account = await accounts_service.create_user_account(
        username="op2", password="pw", role="OPERATOR"
    )
    revoked_user = _attach_session(users_service, revoked_account)
    healthy_user = _attach_session(users_service, healthy_account)

    failing_ws = FakeWebSocket(close_error=RuntimeError("transport broken"))
    healthy_ws = FakeWebSocket()
    task_1 = await _open_and_subscribe(ws_service, revoked_user, failing_ws)
    task_2 = await _open_and_subscribe(ws_service, healthy_user, healthy_ws)

    await accounts_service.delete_user_account_by_user_account_id(
        user_account_id=revoked_account.user_account_id
    )

    # Triggering an event must cleanly handle the failing close without raising and
    # still deliver to the healthy socket.
    healthy_sent_before = len(healthy_ws.sent_json)
    await events_service.trigger_event(
        event_type=EventType.LISTENER_CREATED,
        message="delivered to healthy",
        data={},
    )
    await asyncio.wait_for(task_1, timeout=2.0)
    await healthy_ws.wait_for_sent_count(healthy_sent_before + 1)

    assert failing_ws.close_started.is_set()
    assert all(msg.get("type") != "event" for msg in failing_ws.sent_json)
    assert healthy_ws.sent_json[-1]["message"] == "delivered to healthy"
    assert (
        len(
            events_service.get_registered_event_handlers_from_event_type(
                EventType.LISTENER_CREATED
            )
        )
        == 1
    )

    await healthy_ws.push_disconnect()
    await asyncio.wait_for(task_2, timeout=2.0)


@pytest.mark.anyio
async def test_parent_cancellation_propagates_and_cleans_up_subscriptions(
    stack,
):
    (
        events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    account = await accounts_service.create_user_account(
        username="op1", password="pw", role="OPERATOR"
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

    assert (
        events_service.get_registered_event_handlers_from_event_type(
            EventType.LISTENER_CREATED
        )
        == []
    )


@pytest.mark.anyio
async def test_event_publisher_does_not_block_on_slow_revoked_socket_close(
    stack,
):
    (
        events_service,
        _auth_service,
        accounts_service,
        users_service,
        ws_service,
    ) = stack

    account = await accounts_service.create_user_account(
        username="op1",
        password="pw",
        role="OPERATOR",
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

    await accounts_service.delete_user_account_by_user_account_id(
        user_account_id=account.user_account_id,
    )

    # Event publication returns immediately without waiting for `ws.close()`, and
    # the connection task owns closing and stays alive until `ws.close()` finishes.
    await asyncio.wait_for(
        events_service.trigger_event(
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
        events_service.get_registered_event_handlers_from_event_type(
            event_type=EventType.LISTENER_CREATED,
        )
        == []
    )

    release_close.set()
    await asyncio.wait_for(conn_task, timeout=2.0)
    assert ws.closed_codes == [status.WS_1008_POLICY_VIOLATION]
