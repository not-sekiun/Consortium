"""E2E tests for the WebSocket events API (/api/ws/events) and ticket endpoint (/api/ws/ticket)."""

import asyncio
import datetime
import json
import threading
import uuid

import httpx2
import pytest

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.enums import EventType, State, UserPermissions
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.user_models import UserModel
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel
from consortium.framework._core.utils import utc_now
from consortium.framework.agents import (
    BaseAgentGenerator,
    BaseAgentGeneratorBuildStep,
    BaseAgentTemplate,
)
from consortium.framework.listeners import (
    BaseListener,
    BaseListenerTemplate,
)
from consortium.framework.signal_exceptions import (
    AgentGeneratorBuildStepRuntimeError as SignalBuildStepRuntimeError,
    ListenerRuntimeError as SignalListenerRuntimeError,
)
from consortium.server.objects import user_objects
from consortium.server.services.websocket_tickets_service import (
    TICKET_TIME_TO_LIVE_SECONDS,
)
from tests.api_tests.conftest import login_as
from tests.api_tests.utils import validate_response
from tests.api_tests.websocket_helpers import (
    TICKET_PATH as _TICKET_PATH,
    UNKNOWN_ACCESS_TOKEN as _UNKNOWN_ACCESS_TOKEN,
    UNKNOWN_USER_ID as _UNKNOWN_USER_ID,
    bearer as _bearer,
    extract_token as _extract_token,
    forge_jwt as _forge_jwt,
    issue_ticket_over_http as _issue_ticket_over_http,
    open_with_ticket as _open_with_ticket,
    user_id_of as _user_id_of,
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


async def _subscribe(ws, *event_types: EventType) -> None:
    await ws.send_json({"action": "subscribe", "events": [str(e) for e in event_types]})
    response = await ws.receive_json()
    assert response["success"] is True


async def _assert_ws_closed_with_policy_violation(ws) -> None:
    with pytest.raises(ConnectionError, match="code=1008"):
        await ws.receive_json()
    await ws.wait_closed()


@pytest.fixture
async def unauthenticated_client(app):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        yield client


# ---------------------------------------------------------------------------
# End-to-end login -> ticket -> handshake -> event & HTTP revocation
# ---------------------------------------------------------------------------


async def test_cold_start_login_to_ticketed_websocket_event_delivery(app, ws, services):
    """Full browser flow: POST /api/login -> POST /api/ws/ticket -> WS ?ticket= -> event."""
    fresh_client = await _login_client(app, "admin", "admin")
    try:
        ticket = await _issue_ticket_over_http(fresh_client)
        assert await ws.open(headers={}, query_params={"ticket": ticket})

        event_type = EventType.LISTENER_CREATED
        await _subscribe(ws, event_type)

        await services.events_service.trigger_event(
            event_type=event_type,
            message="cold start handshake",
            data={"key": "value"},
        )
        event_message = await ws.receive_json()
        assert event_message["type"] == "event"
        assert event_message["event_type"] == str(event_type)
        assert event_message["message"] == "cold start handshake"
        assert event_message["data"] == {"key": "value"}
    finally:
        await fresh_client.aclose()


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_deleting_account_blocks_event_delivery_and_closes_socket(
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
        assert await _open_with_ticket(target_ws, target_client)
        assert await _open_with_ticket(admin_ws, admin_client)
        await _subscribe(target_ws, EventType.LISTENER_CREATED)
        await _subscribe(admin_ws, EventType.LISTENER_CREATED)

        assert (
            await admin_client.delete(f"/api/user-accounts/{account_id}")
        ).status_code == 204
        assert (await target_client.get("/api/users/me")).status_code == 401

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


async def test_logout_closes_a_live_events_websocket_and_voids_unused_tickets(
    app, ws_factory
):
    fresh_client = await _login_client(app, "operator", "operator")
    try:
        ws = ws_factory()
        assert await _open_with_ticket(ws, fresh_client)
        await _subscribe(ws, EventType.START_SERVER)
        unused_ticket = await _issue_ticket_over_http(fresh_client)

        assert (await fresh_client.post("/api/logout")).status_code == 204
        assert (await fresh_client.get("/api/users/me")).status_code == 401

        late_ws = ws_factory()
        assert not await late_ws.open(query_params={"ticket": unused_ticket})
        assert late_ws.close_code == 1008

        await ws.send_json({"action": "get_all_events"})
        await _assert_ws_closed_with_policy_violation(ws)
    finally:
        await fresh_client.aclose()


# ---------------------------------------------------------------------------
# Handshake authentication & ticket issuance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "query_params"),
    [
        ({}, {}),
        ({}, {"ticket": ""}),
        ({}, {"ticket": "not-a-ticket-that-was-ever-issued"}),
        ({"authorization": "Basic dXNlcjpwYXNz"}, {}),
        ({"authorization": "Bearer this.is.not.a.valid.jwt"}, {}),
        ({"authorization": f"Bearer {_forge_jwt(_UNKNOWN_ACCESS_TOKEN)}"}, {}),
    ],
)
async def test_handshake_rejects_missing_or_invalid_ticket_and_ignores_headers(
    ws, headers, query_params
):
    accepted = await ws.open(headers=headers, query_params=query_params)
    assert not accepted
    assert ws.close_code == 1008


async def test_valid_authorization_header_without_a_ticket_is_rejected(
    ws, admin_client
):
    accepted = await ws.open(headers=_bearer(_extract_token(admin_client)))
    assert not accepted
    assert ws.close_code == 1008


async def test_connect_with_a_ticket_for_an_unknown_user_id_is_rejected(ws, services):
    ticket = services.websocket_tickets_service.issue_ticket(user_id=_UNKNOWN_USER_ID)
    accepted = await ws.open(query_params={"ticket": ticket})
    assert not accepted
    assert ws.close_code == 1008


async def test_all_authenticated_roles_can_connect_and_disconnect(ws, client):
    assert await _open_with_ticket(ws, client)
    await ws.close()


async def test_replayed_ticket_is_rejected(ws_factory, admin_client):
    ticket = await _issue_ticket_over_http(admin_client)
    first = ws_factory()
    assert await first.open(query_params={"ticket": ticket})

    replayed = ws_factory()
    assert not await replayed.open(query_params={"ticket": ticket})
    assert replayed.close_code == 1008


async def test_ticket_expiry_enforced_at_handshake(
    ws_factory, admin_client, ticket_clock
):
    still_valid_ticket = await _issue_ticket_over_http(admin_client)
    ticket_clock.advance(TICKET_TIME_TO_LIVE_SECONDS - 1)
    assert await ws_factory().open(query_params={"ticket": still_valid_ticket})

    expired_ticket = await _issue_ticket_over_http(admin_client)
    ticket_clock.advance(TICKET_TIME_TO_LIVE_SECONDS + 1)
    expired_ws = ws_factory()
    assert not await expired_ws.open(query_params={"ticket": expired_ticket})
    assert expired_ws.close_code == 1008


async def test_expired_session_loses_http_open_sockets_and_tickets(
    app, ws_factory, services, monkeypatch
):
    # A login from long enough ago that its session has two seconds left.
    lifetime = datetime.timedelta(
        hours=services.server_config_service.server_config.sessions.lifetime_hours
    )
    monkeypatch.setattr(
        user_objects,
        "utc_now",
        lambda: utc_now() - lifetime + datetime.timedelta(seconds=2),
    )
    async with login_as(app, "operator", "operator") as client:
        user_id = _user_id_of(client, services)
        open_ws = ws_factory()
        assert await _open_with_ticket(open_ws, client)
        unused_ticket = await _issue_ticket_over_http(client)

        async with asyncio.timeout(5):
            while services.users_service.has_active_session(user_id=user_id):
                await asyncio.sleep(0.05)

        response = await client.get("/api/users/me")
        assert response.status_code == 401
        assert response.content == b""

    await open_ws.send_json({"action": "get_all_events"})
    with pytest.raises(ConnectionError, match="code=1008"):
        await open_ws.receive_json()

    late_ws = ws_factory()
    assert not await late_ws.open(query_params={"ticket": unused_ticket})
    assert late_ws.close_code == 1008


async def test_ticket_is_redeemed_on_the_event_loop(
    ws, admin_client, services, monkeypatch
):
    # The ticket store has no lock: it relies on every access running on the event loop.
    # A handshake that redeems in a worker thread fails only when it races with another
    # ticket being issued, so the thread is checked instead of the failure.
    redeem_ticket = services.websocket_tickets_service.redeem_ticket
    redeeming_threads = []

    def recording_redeem_ticket(ticket: str) -> str:
        redeeming_threads.append(threading.get_ident())
        return redeem_ticket(ticket=ticket)

    monkeypatch.setattr(
        services.websocket_tickets_service, "redeem_ticket", recording_redeem_ticket
    )
    assert await _open_with_ticket(ws, admin_client)
    assert redeeming_threads == [threading.get_ident()]


@pytest.mark.parametrize(
    "token",
    ["this.is.not.a.valid.jwt", _forge_jwt(_UNKNOWN_ACCESS_TOKEN)],
)
async def test_issue_ticket_rejects_invalid_jwt_with_401(unauthenticated_client, token):
    response = await unauthenticated_client.post(_TICKET_PATH, headers=_bearer(token))
    assert response.status_code == 401


async def test_use_events_websocket_permission_enforced_on_ticket_and_handshake(
    ws_factory,
    admin_client,
    spectator_client,
    services,
    spectator_role_without_events_websocket_permission,
):
    validate_response(
        test_response=await spectator_client.post(_TICKET_PATH),
        expected_error_code="FORBIDDEN_ERROR",
        expected_status_code=403,
    )

    # The endpoint above needs the stripped permission, so mint straight from the
    # service: the handshake must refuse based on the user the ticket is bound to, even
    # when an Authorization header names one who has the permission.
    ticket = services.websocket_tickets_service.issue_ticket(
        user_id=_user_id_of(spectator_client, services=services),
    )
    stripped_ws = ws_factory()
    assert not await stripped_ws.open(
        headers=_bearer(_extract_token(admin_client)), query_params={"ticket": ticket}
    )
    assert stripped_ws.close_code == 1008

    # Under the same conditions a user whose role keeps the permission still gets in,
    # so the refusal above is down to the spectator's role, not the socket being down.
    assert await ws_factory().open(
        headers=_bearer(_extract_token(spectator_client)),
        query_params={"ticket": await _issue_ticket_over_http(admin_client)},
    )


async def test_the_channels_websocket_permission_alone_also_issues_a_ticket(
    spectator_client,
    services,
    spectator_role_without_events_websocket_permission,
):
    role_id = spectator_role_without_events_websocket_permission
    role = await services.authorization_service.get_role_by_role_id(role_id=role_id)
    await services.authorization_service.update_role_by_role_id(
        role_id=role_id,
        permissions=[*role.permissions, UserPermissions.USE_CHANNELS_WEBSOCKET],
    )

    validate_response(
        test_response=await spectator_client.post(_TICKET_PATH),
        expected_model=WebsocketTicketModel,
        expected_status_code=200,
    )


async def test_issued_ticket_reports_service_ttl_and_openapi_operation_id(
    app, admin_client, services
):
    response = validate_response(
        test_response=await admin_client.post(_TICKET_PATH),
        expected_model=WebsocketTicketModel,
        expected_status_code=200,
    )
    assert response.json()["time_to_live_seconds"] == TICKET_TIME_TO_LIVE_SECONDS
    services.websocket_tickets_service.redeem_ticket(ticket=response.json()["ticket"])

    post_operation = app.openapi()["paths"][_TICKET_PATH]["post"]
    assert post_operation["operationId"] == "issue_websocket_ticket"
    assert "WebsocketTicketModel" in json.dumps(post_operation["responses"]["200"])


# ---------------------------------------------------------------------------
# Event listing, subscriptions, validation, delivery, & disconnect cleanup
# ---------------------------------------------------------------------------


async def test_subscription_listing_and_lifecycle(ws, admin_client):
    await _open_with_ticket(ws, admin_client)
    all_events = sorted(str(et) for et in EventType)

    await ws.send_json({"action": "get_all_events"})
    assert sorted((await ws.receive_json())["data"]) == all_events

    await ws.send_json({"action": "get_subscribed_events"})
    assert (await ws.receive_json())["data"] == []

    await ws.send_json({"action": "get_unsubscribed_events"})
    assert sorted((await ws.receive_json())["data"]) == all_events

    events = [str(EventType.LISTENER_CREATED), str(EventType.LISTENER_REMOVED)]
    await ws.send_json({"action": "subscribe", "events": events})
    assert (await ws.receive_json())["success"] is True

    await ws.send_json({"action": "get_subscribed_events"})
    assert sorted((await ws.receive_json())["data"]) == sorted(events)

    await ws.send_json({"action": "get_unsubscribed_events"})
    unsubscribed = (await ws.receive_json())["data"]
    for event in events:
        assert event not in unsubscribed

    await ws.send_json({"action": "unsubscribe", "events": [events[0]]})
    assert (await ws.receive_json())["success"] is True

    await ws.send_json({"action": "get_subscribed_events"})
    assert (await ws.receive_json())["data"] == [events[1]]


async def test_subscribe_and_unsubscribe_are_idempotent(ws, admin_client, services):
    await _open_with_ticket(ws, admin_client)

    event = str(EventType.PAYLOAD_CREATED)
    other_event = str(EventType.PAYLOAD_UPDATED)
    await _subscribe(ws, EventType.PAYLOAD_CREATED)

    await ws.send_json({"action": "subscribe", "events": [event, other_event]})
    assert (await ws.receive_json())["success"] is True

    await services.events_service.trigger_event(
        event_type=EventType.PAYLOAD_CREATED,
        message="delivered once",
        data={},
    )
    event_msg = await ws.receive_json()
    assert event_msg["message"] == "delivered once"
    assert not ws.has_pending_messages()

    await ws.send_json(
        {
            "action": "unsubscribe",
            "events": [event, other_event, str(EventType.USER_LOGGED_OUT)],
        }
    )
    assert (await ws.receive_json())["success"] is True

    await ws.send_json({"action": "get_subscribed_events"})
    assert (await ws.receive_json())["data"] == []


@pytest.mark.parametrize("action", ["subscribe", "unsubscribe"])
@pytest.mark.parametrize("events", [["NOT_A_REAL_EVENT"], ["BAD_1", "BAD_2"]])
async def test_invalid_event_types_return_one_error_per_event(
    ws, admin_client, action, events
):
    await _open_with_ticket(ws, admin_client)

    await ws.send_json({"action": action, "events": events})
    response = await ws.receive_json()

    assert response["type"] == "response"
    assert response["success"] is False
    assert len(response["errors"]) == len(events)
    assert {e["code"] for e in response["errors"]} == {"INVALID_EVENT_TYPE_ERROR"}
    assert [e["detail"]["event"] for e in response["errors"]] == events


@pytest.mark.parametrize("action", ["subscribe", "unsubscribe"])
async def test_duplicate_events_in_single_action_rejected_without_closing(
    ws, admin_client, action
):
    await _open_with_ticket(ws, admin_client)
    event = str(EventType.AGENT_CHECKED_IN)
    if action == "unsubscribe":
        await _subscribe(ws, EventType.AGENT_CHECKED_IN)

    await ws.send_json({"action": action, "events": [event, event]})
    response = await ws.receive_json()
    assert response["success"] is False
    assert response["errors"][0]["code"] == "INVALID_MESSAGE_FORMAT_ERROR"

    await ws.send_json({"action": "get_subscribed_events"})
    subscribed = await ws.receive_json()
    assert subscribed["success"] is True
    assert (event in subscribed["data"]) is (action == "unsubscribe")


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "do_something_unknown"},
        {"action": "subscribe"},
        {"action": "unsubscribe"},
        {"events": [str(EventType.START_SERVER)]},
    ],
)
async def test_malformed_action_messages_return_format_error(ws, admin_client, payload):
    await _open_with_ticket(ws, admin_client)

    await ws.send_json(payload)
    response = await ws.receive_json()

    assert response["type"] == "response"
    assert response["success"] is False
    assert response["errors"][0]["code"] == "INVALID_MESSAGE_FORMAT_ERROR"


async def test_event_delivery_filtering_and_unsubscribe(ws, admin_client, services):
    await _open_with_ticket(ws, admin_client)
    await _subscribe(ws, EventType.ARTIFACT_CREATED)

    await services.events_service.trigger_event(
        event_type=EventType.ARTIFACT_DELETED,
        message="not subscribed",
        data={},
    )
    assert not ws.has_pending_messages()

    await services.events_service.trigger_event(
        event_type=EventType.ARTIFACT_CREATED,
        message="test trigger",
        data={"key": "value"},
    )
    event_msg = await ws.receive_json()
    assert event_msg["type"] == "event"
    assert event_msg["event_type"] == str(EventType.ARTIFACT_CREATED)
    assert event_msg["message"] == "test trigger"
    assert event_msg["data"] == {"key": "value"}

    await ws.send_json(
        {"action": "unsubscribe", "events": [str(EventType.ARTIFACT_CREATED)]}
    )
    assert (await ws.receive_json())["success"] is True

    await services.events_service.trigger_event(
        event_type=EventType.ARTIFACT_CREATED,
        message="after unsubscribe",
        data={},
    )
    assert not ws.has_pending_messages()


# UTF-8 has no encoding for half of a surrogate pair, which a name can have. A frame with
# one used to end the connection of every subscriber.
async def test_an_event_with_unencodable_text_is_delivered_readable(
    ws, admin_client, services
):
    await _open_with_ticket(ws, admin_client)
    await _subscribe(ws, EventType.ARTIFACT_CREATED)

    await services.events_service.trigger_event(
        event_type=EventType.ARTIFACT_CREATED,
        message="Created \ud800",
        data={"name": "caf\udce9 \u00e9"},
    )

    event = await ws.receive_json()
    # Escaped, as the test runner cannot report a text that has no encoding either.
    assert ascii(event["message"]) == "'Created ?'"
    assert event["data"] == {"name": "caf? \u00e9"}


async def test_a_login_is_delivered_as_a_user_logged_in_event(app, ws, admin_client):
    await _open_with_ticket(ws, admin_client)
    await _subscribe(ws, EventType.USER_LOGGED_IN)

    fresh_client = await _login_client(app, "operator", "operator")
    try:
        event_message = await asyncio.wait_for(ws.receive_json(), 5)
    finally:
        await fresh_client.aclose()

    assert event_message["event_type"] == str(EventType.USER_LOGGED_IN)
    user = UserModel.model_validate(event_message["data"])
    assert user.username == "operator"


async def test_multiple_clients_both_receive_same_event(
    ws_factory, admin_client, operator_client, services
):
    ws1 = ws_factory()
    ws2 = ws_factory()
    await _open_with_ticket(ws1, admin_client)
    await _open_with_ticket(ws2, operator_client)
    await _subscribe(ws1, EventType.ASSET_UPDATED)
    await _subscribe(ws2, EventType.ASSET_UPDATED)

    await services.events_service.trigger_event(
        event_type=EventType.ASSET_UPDATED,
        message="broadcast",
        data={},
    )
    assert (await ws1.receive_json())["type"] == "event"
    assert (await ws2.receive_json())["type"] == "event"


async def test_disconnect_deregisters_event_handlers(ws, admin_client, services):
    events_service = services.events_service

    def handlers():
        return list(
            events_service.get_registered_event_handlers_from_event_type(
                event_type=EventType.PAYLOAD_DELETED
            )
        )

    before = handlers()
    await _open_with_ticket(ws, admin_client)
    await _subscribe(ws, EventType.PAYLOAD_DELETED)
    assert len(handlers()) == len(before) + 1

    # Returns once the server has finished handling the disconnect.
    await ws.close()

    assert handlers() == before


async def test_listener_runtime_error_is_delivered_over_events_websocket(
    ws, admin_client, services
):
    class _ErrListener(BaseListener):
        async def on_running(self) -> None:
            raise SignalListenerRuntimeError("listener boom", detail={"reason": "test"})

    class _ErrListenerTemplate(BaseListenerTemplate):
        label = f"consortium.listeners.ws_err_{uuid.uuid4().hex[:8]}"
        name = "WS Error Listener"
        description = "Test listener that errors at runtime."
        version = "0.1.0"
        compatible_framework_version = ">=0.1.0a1"
        authors = {"test"}
        listener = _ErrListener
        listener_type = "ws_err_listener_type"
        options = set()

        def resolve_listener_endpoint(self, parameters: dict) -> str:
            return "http://127.0.0.1:9999"

    template = _ErrListenerTemplate()
    extension_services = services.to_extension_services(extension_label=template.label)
    template._services = extension_services
    listener = template.create_listener(name="ws-err-listener", parameters={})
    services.listeners_service.add_listener(listener)

    try:
        await _open_with_ticket(ws, admin_client)
        await _subscribe(ws, EventType.LISTENER_RUNTIME_ERRORED)

        await services.listeners_service.start_listener_by_listener_id(
            listener.listener_id
        )
        await asyncio.wait_for(listener.wait_until_stopped(), 5)
        event_message = await asyncio.wait_for(ws.receive_json(), 5)
    finally:
        services.listeners_service.remove_listener_by_listener_id(listener.listener_id)

    assert event_message["type"] == "event"
    assert event_message["event_type"] == str(EventType.LISTENER_RUNTIME_ERRORED)
    assert "listener boom" in event_message["message"]
    model = ListenerModel.model_validate(event_message["data"])
    assert str(model.listener_id) == str(listener.listener_id)
    assert model.status.state is State.ERRORED
    assert model.status.error is not None
    assert model.status.error.code == "LISTENER_RUNTIME_ERROR"


async def test_agent_generator_runtime_error_is_delivered_over_events_websocket(
    ws, admin_client, services
):
    class _ErrBuildStep(BaseAgentGeneratorBuildStep):
        name = "Failing Step"
        description = "Fails at runtime."

        async def build(self, parameters: dict) -> None:
            raise SignalBuildStepRuntimeError("build step boom")

    class _ErrAgentGenerator(BaseAgentGenerator):
        agent_generator_build_steps = [_ErrBuildStep]

    class _ErrAgentTemplate(BaseAgentTemplate):
        label = f"consortium.agents.ws_err_{uuid.uuid4().hex[:8]}"
        name = "WS Error Agent"
        description = "Test generator that errors at runtime."
        version = "0.1.0"
        compatible_framework_version = ">=0.1.0a1"
        authors = {"test"}
        agent_generator = _ErrAgentGenerator
        agent_type = "ws_err_agent_type"
        compatible_listener_types = set()
        options = set()

    template = _ErrAgentTemplate()
    template._services = services.to_extension_services(extension_label=template.label)
    generator = template.create_agent_generator(name="ws-err-generator", parameters={})
    services.agent_generators_service.add_agent_generator(generator)

    try:
        await _open_with_ticket(ws, admin_client)
        await _subscribe(ws, EventType.AGENT_GENERATOR_RUNTIME_ERRORED)

        await services.agent_generators_service.start_agent_generator_by_agent_generator_id(
            generator.agent_generator_id
        )
        await asyncio.wait_for(generator.wait_until_stopped(), 5)
        event_message = await asyncio.wait_for(ws.receive_json(), 5)
    finally:
        services.agent_generators_service.remove_agent_generator_by_agent_generator_id(
            generator.agent_generator_id
        )

    assert event_message["type"] == "event"
    assert event_message["event_type"] == str(EventType.AGENT_GENERATOR_RUNTIME_ERRORED)
    assert "Failing Step" in event_message["message"]
    model = AgentGeneratorModel.model_validate(event_message["data"])
    assert str(model.agent_generator_id) == str(generator.agent_generator_id)
    assert model.status.state is State.ERRORED
    assert model.status.error is not None
    assert model.status.error.code == "AGENT_GENERATOR_RUNTIME_ERROR"
