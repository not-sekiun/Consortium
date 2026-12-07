"""E2E tests for lazy per-send/per-receive events WebSocket validity checks on
account delete, role change, role permission removal, logout, and handshake race."""

import asyncio
import uuid

import httpx2
import pytest
from fastapi import WebSocket

from consortium.framework.event_hooks.event_type import EventType
from consortium.server.objects.user_account_objects import UserPermissions
from tests.api_tests.websocket_helpers import (
    issue_ticket_over_http,
    open_with_ticket,
)

pytestmark = pytest.mark.anyio


async def _login_client(app, username: str, password: str) -> httpx2.AsyncClient:
    client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
    )
    response = await client.post(
        "/api/login",
        data={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    return client


async def _subscribe(ws, event_type: EventType) -> None:
    await ws.send_json({"action": "subscribe", "events": [str(event_type)]})
    response = await ws.receive_json()
    assert response["success"] is True


async def _assert_ws_closed_with_policy_violation(ws) -> None:
    with pytest.raises(ConnectionError, match="code=1008"):
        await ws.receive_json()
    assert ws._task is not None
    await asyncio.wait_for(ws._task, timeout=2.0)


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_deleting_account_blocks_event_delivery_and_closes_socket_on_send(
    app, admin_client, ws_factory, services, role_ids
):
    username = f"ephemeral-{uuid.uuid4().hex[:8]}"
    create_resp = await admin_client.post(
        "/api/user-accounts",
        json={
            "username": username,
            "password": "secret",
            "role_id": role_ids["OPERATOR"],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    account_id = create_resp.json()["user_account_id"]

    target_client = await _login_client(app, username, "secret")
    try:
        target_ws = ws_factory()
        admin_ws = ws_factory()
        assert await open_with_ticket(target_ws, target_client)
        assert await open_with_ticket(admin_ws, admin_client)

        await _subscribe(target_ws, EventType.LISTENER_CREATED)
        await _subscribe(admin_ws, EventType.LISTENER_CREATED)

        delete_resp = await admin_client.delete(f"/api/user-accounts/{account_id}")
        assert delete_resp.status_code == 204
        assert (await target_client.get("/api/users/me")).status_code == 401

        # Triggering the subscribed event checks validity before sending: target_ws
        # receives a 1008 close instead of the event, while admin_ws receives the event.
        await services.events_service.trigger_event(
            event_type=EventType.LISTENER_CREATED,
            message="after delete",
            data={},
        )
        await _assert_ws_closed_with_policy_violation(target_ws)

        event_msg = await admin_ws.receive_json()
        assert event_msg["type"] == "event"
        assert event_msg["message"] == "after delete"
    finally:
        await target_client.aclose()


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_changing_account_role_blocks_event_delivery_and_closes_socket(
    app, admin_client, ws_factory, services, role_ids
):
    username = f"downgraded-{uuid.uuid4().hex[:8]}"
    create_resp = await admin_client.post(
        "/api/user-accounts",
        json={
            "username": username,
            "password": "secret",
            "role_id": role_ids["OPERATOR"],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    account_id = create_resp.json()["user_account_id"]

    target_client = await _login_client(app, username, "secret")
    try:
        target_ws = ws_factory()
        admin_ws = ws_factory()
        assert await open_with_ticket(target_ws, target_client)
        assert await open_with_ticket(admin_ws, admin_client)

        await _subscribe(target_ws, EventType.ASSET_CREATED)
        await _subscribe(admin_ws, EventType.ASSET_CREATED)

        patch_resp = await admin_client.patch(
            f"/api/user-accounts/{account_id}",
            json={"role_id": role_ids["SPECTATOR"]},
        )
        assert patch_resp.status_code == 200
        assert (await target_client.get("/api/users/me")).status_code == 401

        await services.events_service.trigger_event(
            event_type=EventType.ASSET_CREATED,
            message="after downgrade",
            data={},
        )
        await _assert_ws_closed_with_policy_violation(target_ws)

        event_msg = await admin_ws.receive_json()
        assert event_msg["type"] == "event"
        assert event_msg["message"] == "after downgrade"
    finally:
        await target_client.aclose()


async def test_logout_closes_live_events_websocket_on_next_receive(app, ws_factory):
    client = await _login_client(app, "operator", "operator")
    try:
        ws = ws_factory()
        assert await open_with_ticket(ws, client)
        await _subscribe(ws, EventType.START_SERVER)

        logout_resp = await client.post("/api/logout")
        assert logout_resp.status_code == 204
        assert (await client.get("/api/users/me")).status_code == 401

        # Sending any client action after logout is rejected and closes with 1008.
        await ws.send_json({"action": "get_all_events"})
        await _assert_ws_closed_with_policy_violation(ws)
    finally:
        await client.aclose()


async def test_removing_role_permission_closes_socket_on_send_and_receive(
    app, admin_client, ws_factory, services
):
    auth_service = services.authorization_service
    accounts_service = services.user_accounts_service
    permissions = [UserPermissions.USE_EVENTS_WEBSOCKET, UserPermissions.READ_OWN_USER]
    custom_role = await auth_service.create_role(
        name=f"TEMP_ROLE_{uuid.uuid4().hex[:8].upper()}",
        description="",
        permissions=permissions,
    )
    username = f"custom-{uuid.uuid4().hex[:8]}"
    account = await accounts_service.create_user_account(
        username=username, password="secret", role_id=custom_role.role_id
    )
    try:
        # 1) Removing USE_EVENTS_WEBSOCKET blocks the next pushed event and closes ws_1.
        client_1 = await _login_client(app, username, "secret")
        try:
            ws_1 = ws_factory()
            admin_ws = ws_factory()
            assert await open_with_ticket(ws_1, client_1)
            assert await open_with_ticket(admin_ws, admin_client)
            await _subscribe(ws_1, EventType.LISTENER_CREATED)
            await _subscribe(admin_ws, EventType.LISTENER_CREATED)

            await auth_service.update_role_by_role_id(
                role_id=custom_role.role_id,
                permissions=[UserPermissions.READ_OWN_USER],
            )
            await services.events_service.trigger_event(
                event_type=EventType.LISTENER_CREATED,
                message="perm removed",
                data={},
            )
            await _assert_ws_closed_with_policy_violation(ws_1)

            event_msg = await admin_ws.receive_json()
            assert event_msg["message"] == "perm removed"
        finally:
            await client_1.aclose()

        # 2) Removing it again closes a live socket on its next received action.
        await auth_service.update_role_by_role_id(
            role_id=custom_role.role_id, permissions=permissions
        )
        client_2 = await _login_client(app, username, "secret")
        try:
            ws_2 = ws_factory()
            assert await open_with_ticket(ws_2, client_2)

            await auth_service.update_role_by_role_id(
                role_id=custom_role.role_id,
                permissions=[UserPermissions.READ_OWN_USER],
            )
            await ws_2.send_json({"action": "get_all_events"})
            await _assert_ws_closed_with_policy_violation(ws_2)
        finally:
            await client_2.aclose()
    finally:
        await accounts_service.delete_user_account_by_user_account_id(
            user_account_id=account.user_account_id
        )
        await auth_service.delete_role_by_role_id(role_id=custom_role.role_id)


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_handshake_race_delete_during_accept_closes_connection(
    app, admin_client, ws_factory, services, role_ids, monkeypatch
):
    username = f"race-{uuid.uuid4().hex[:8]}"
    create_resp = await admin_client.post(
        "/api/user-accounts",
        json={
            "username": username,
            "password": "secret",
            "role_id": role_ids["OPERATOR"],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    account_id = create_resp.json()["user_account_id"]

    target_client = await _login_client(app, username, "secret")
    try:
        ticket = await issue_ticket_over_http(target_client)
        original_accept = WebSocket.accept
        revoked = False

        async def _accept_and_revoke(self, *args, **kwargs):
            nonlocal revoked
            await original_accept(self, *args, **kwargs)
            if not revoked:
                revoked = True
                await services.user_accounts_service.delete_user_account_by_user_account_id(
                    user_account_id=account_id
                )

        monkeypatch.setattr(WebSocket, "accept", _accept_and_revoke)

        ws = ws_factory()
        accepted = await ws.open(query_params={"ticket": ticket})
        if accepted:
            await _assert_ws_closed_with_policy_violation(ws)
        else:
            assert ws.close_code == 1008
    finally:
        await target_client.aclose()
