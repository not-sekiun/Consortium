"""Unit tests for the client's websockets events API, covering how it authenticates.

The handshake is authenticated with a single use ticket, so what these tests are really
pinning down is that a ticket is minted per connection attempt and never reused: a stale
ticket presents as an intermittent server side rejection rather than as the client fault
it is.
"""

import asyncio
import json
import urllib.parse
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import websockets
from aiohttp import ClientConnectionError
from websockets.datastructures import Headers
from websockets.exceptions import (
    ConnectionClosed,
    ConnectionClosedError,
    ConnectionClosedOK,
    InvalidHandshake,
    InvalidStatus,
)
from websockets.frames import Close
from websockets.http11 import Response

import consortium.api.events as websockets_events_api_module
from consortium.api.events import WebsocketsEventsAPI
from consortium.api.exceptions import (
    EventHandlerNotSubscribedError,
    EventTypeNotSubscribedError,
    InvalidServerWebsocketAPIResponseError,
    RestAPIOperationError,
    RestAPIProtocolError,
    WebsocketsAPIFailedToConnectError,
    WebsocketsAPIFailedToObtainTicketError,
    WebsocketsAPINotConnectedError,
    WebsocketsAPITicketRejectedError,
    WebsocketsEventsAccessRevokedError,
    WebsocketsEventsConnectionLostError,
    WebsocketsEventsErrorResponseError,
    WebsocketsEventsReceiverError,
)
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel
from tests.client_tests.conftest import FakeControlSocket

pytestmark = pytest.mark.anyio


class _FakeRestAPI:
    # Stands in for the client's REST API. Every call hands back a ticket that has never
    # been handed out before, so a reused one is trivially visible in what the handshake
    # was driven with.
    def __init__(
        self,
        error_to_raise: Exception | None = None,
        remote_host: str = "127.0.0.1",
        remote_port: int = 9999,
    ):
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.use_tls = False
        self.tls_ca_file = None
        self.issued_tickets: list[str] = []
        self._error_to_raise = error_to_raise

    async def issue_websocket_ticket(self):
        if self._error_to_raise is not None:
            raise self._error_to_raise

        ticket = f"ticket-{len(self.issued_tickets) + 1}"
        self.issued_tickets.append(ticket)
        return WebsocketTicketModel(ticket=ticket, time_to_live_seconds=30)


class _FakeWebsocket:
    async def close(self) -> None:
        return None


class _FakeConnect:
    # Replaces `websockets.connect`, recording every URL a handshake was attempted with.
    def __init__(self, error_to_raise: Exception | None = None):
        self.urls: list[str] = []
        self._error_to_raise = error_to_raise

    async def __call__(self, url: str, **_kwargs):
        self.urls.append(url)
        if self._error_to_raise is not None:
            raise self._error_to_raise
        return _FakeWebsocket()


@pytest.fixture
def fake_connect(monkeypatch):
    def _install(error_to_raise: Exception | None = None) -> _FakeConnect:
        connect = _FakeConnect(error_to_raise=error_to_raise)
        monkeypatch.setattr(
            websockets_events_api_module.websockets,
            "connect",
            connect,
        )
        return connect

    return _install


def _ticket_in(url: str) -> str:
    query_string = urllib.parse.urlparse(url).query
    return urllib.parse.parse_qs(query_string, keep_blank_values=True)["ticket"][0]


async def test_connect_authenticates_the_handshake_with_a_ticket(fake_connect):
    connect = fake_connect()
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    rest_api = _FakeRestAPI()
    await events_api.connect(rest_api=rest_api)

    assert events_api.connected
    assert rest_api.issued_tickets == ["ticket-1"]
    assert _ticket_in(connect.urls[0]) == "ticket-1"


async def test_reconnecting_mints_and_uses_a_brand_new_ticket(fake_connect):
    """A second connection must never present the ticket the first one spent.

    This is the automatable half of the "restart the server and reconnect" check: a ticket
    is single use, so a reconnect that reused one would be refused by the server every time
    while looking, from the client, like a server that intermittently rejects good
    credentials.
    """
    connect = fake_connect()
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)
    rest_api = _FakeRestAPI()

    await events_api.connect(rest_api=rest_api)
    await events_api.disconnect()
    await events_api.connect(rest_api=rest_api)

    # Two connection attempts, two issuances, and the second handshake carried the second
    # ticket rather than the first one over again.
    assert len(rest_api.issued_tickets) == 2
    first_ticket, second_ticket = (_ticket_in(url) for url in connect.urls)
    assert first_ticket != second_ticket
    assert [first_ticket, second_ticket] == rest_api.issued_tickets


async def test_a_rest_api_error_while_obtaining_a_ticket_is_typed(fake_connect):
    connect = fake_connect()
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)
    rest_api = _FakeRestAPI(
        error_to_raise=RestAPIOperationError(
            status_code=503,
            code="SERVICE_UNAVAILABLE_ERROR",
            message="Too many outstanding tickets.",
            detail=None,
        ),
    )

    with pytest.raises(WebsocketsAPIFailedToObtainTicketError) as raised:
        await events_api.connect(rest_api=rest_api)

    # The underlying reason has to reach the operator: without it the message says only
    # that a ticket could not be had, and never why.
    assert "Too many outstanding tickets." in str(raised.value)
    # No handshake may be attempted without a ticket to attempt it with.
    assert connect.urls == []
    assert not events_api.connected


async def test_an_unreachable_server_while_obtaining_a_ticket_is_typed(fake_connect):
    # The REST call failing at the transport level is exactly the case a reconnect after a
    # server restart runs into, and it raises out of aiohttp rather than as one of the
    # client's own REST API errors.
    fake_connect()
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)
    rest_api = _FakeRestAPI(error_to_raise=ClientConnectionError("connection refused"))

    with pytest.raises(WebsocketsAPIFailedToObtainTicketError):
        await events_api.connect(rest_api=rest_api)

    assert not events_api.connected


@pytest.mark.schema_mismatch
async def test_a_ticket_response_not_matching_the_schema_is_typed(fake_connect):
    fake_connect()
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)
    # The REST API rejects a ticket response that is not a ticket.
    rest_api = _FakeRestAPI(
        error_to_raise=RestAPIProtocolError(
            method="POST",
            url="http://127.0.0.1:9999/api/ws/tickets",
            status_code=200,
            message="The response did not match the expected schema",
        )
    )

    with pytest.raises(WebsocketsAPIFailedToObtainTicketError):
        await events_api.connect(rest_api=rest_api)

    assert not events_api.connected


async def test_a_handshake_rejected_with_an_http_error_reports_the_ticket_was_refused(
    fake_connect,
):
    # How a refused ticket actually arrives: the server rejects the handshake before
    # accepting it, which its ASGI stack turns into an HTTP 403 on the handshake response.
    fake_connect(
        error_to_raise=InvalidStatus(Response(403, "Forbidden", Headers())),
    )
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    with pytest.raises(WebsocketsAPITicketRejectedError):
        await events_api.connect(rest_api=_FakeRestAPI())


async def test_a_handshake_closed_with_a_policy_violation_reports_the_same(
    fake_connect,
):
    fake_connect(
        error_to_raise=ConnectionClosed(Close(1008, "policy violation"), None, None),
    )
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    with pytest.raises(WebsocketsAPITicketRejectedError):
        await events_api.connect(rest_api=_FakeRestAPI())


async def test_a_handshake_that_fails_for_any_other_reason_is_not_blamed_on_the_ticket(
    fake_connect,
):
    # A server that is not a Consortium server at all, or one that is not there: the
    # generic failure, which must not be reported as a rejected ticket.
    fake_connect(error_to_raise=InvalidHandshake("not a websocket server"))
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    with pytest.raises(WebsocketsAPIFailedToConnectError):
        await events_api.connect(rest_api=_FakeRestAPI())


async def _subscribe(api, socket, handler, event_type="AGENT_UPDATED"):
    operation = asyncio.create_task(api.subscribe_to_event(event_type, handler))
    assert await socket.sent.get() == {"action": "subscribe", "events": [event_type]}
    socket.reply()
    await asyncio.wait_for(operation, 1)


async def test_subscribe_to_events_batches_new_events_into_one_message(
    connection,
):
    api, socket = connection
    h1, h2, h3 = AsyncMock(), AsyncMock(), AsyncMock()

    operation = asyncio.create_task(
        api.subscribe_to_events({"EV_ONE": h1, "EV_TWO": h2, "EV_THREE": h3})
    )
    sent = await asyncio.wait_for(socket.sent.get(), 1)
    assert sent == {"action": "subscribe", "events": ["EV_ONE", "EV_TWO", "EV_THREE"]}
    # Handlers must be registered before the ack so early events are not dropped.
    assert await api.get_all_event_handlers() == {
        "EV_ONE": [h1],
        "EV_TWO": [h2],
        "EV_THREE": [h3],
    }
    socket.reply()
    await asyncio.wait_for(operation, 1)
    assert socket.sent.empty()


async def test_subscribe_to_events_only_sends_unsubscribed_events(
    connection,
):
    api, socket = connection
    h1, h2, h3 = AsyncMock(), AsyncMock(), AsyncMock()

    first = asyncio.create_task(api.subscribe_to_event("EV_ONE", h1))
    assert await asyncio.wait_for(socket.sent.get(), 1) == {
        "action": "subscribe",
        "events": ["EV_ONE"],
    }
    socket.reply()
    await asyncio.wait_for(first, 1)

    batch = asyncio.create_task(api.subscribe_to_events({"EV_ONE": h2, "EV_TWO": h3}))
    assert await asyncio.wait_for(socket.sent.get(), 1) == {
        "action": "subscribe",
        "events": ["EV_TWO"],
    }
    socket.reply()
    await asyncio.wait_for(batch, 1)
    assert socket.sent.empty()
    assert await api.get_all_event_handlers() == {"EV_ONE": [h1, h2], "EV_TWO": [h3]}


async def test_subscribe_to_events_skips_wire_when_empty_or_all_subscribed(
    connection,
):
    api, socket = connection
    h1, h2 = AsyncMock(), AsyncMock()

    await api.subscribe_to_events({})
    assert socket.sent.empty()

    first = asyncio.create_task(api.subscribe_to_event("EV_ONE", h1))
    await socket.sent.get()
    socket.reply()
    await asyncio.wait_for(first, 1)

    await api.subscribe_to_events({"EV_ONE": h2})
    assert socket.sent.empty()
    assert await api.get_all_event_handlers() == {"EV_ONE": [h1, h2]}


async def test_subscribe_to_events_rolls_back_local_mutations_on_wire_failure(
    connection,
):
    api, socket = connection
    h1, h2, h3 = AsyncMock(), AsyncMock(), AsyncMock()

    first = asyncio.create_task(api.subscribe_to_event("EV_ONE", h1))
    await socket.sent.get()
    socket.reply()
    await asyncio.wait_for(first, 1)

    # Include both a shared handler (same callback as pre-existing) and new events.
    batch = asyncio.create_task(
        api.subscribe_to_events({"EV_ONE": h1, "EV_TWO": h2, "EV_THREE": h3})
    )
    assert await asyncio.wait_for(socket.sent.get(), 1) == {
        "action": "subscribe",
        "events": ["EV_TWO", "EV_THREE"],
    }
    socket.error_reply()

    with pytest.raises(WebsocketsEventsErrorResponseError):
        await asyncio.wait_for(batch, 1)

    assert socket.sent.empty()
    assert await api.get_all_event_handlers() == {"EV_ONE": [h1]}


async def test_unsubscribe_from_events_batches_only_last_handler_removals(
    connection,
):
    api, socket = connection
    h1, h2, h3, h4 = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()

    sub1 = asyncio.create_task(
        api.subscribe_to_events({"EV_SHARED": h1, "EV_TWO": h3, "EV_THREE": h4})
    )
    await socket.sent.get()
    socket.reply()
    await asyncio.wait_for(sub1, 1)
    await api.subscribe_to_events({"EV_SHARED": h2})

    unsub = asyncio.create_task(
        api.unsubscribe_from_events({"EV_SHARED": h1, "EV_TWO": h3, "EV_THREE": None})
    )
    assert await asyncio.wait_for(socket.sent.get(), 1) == {
        "action": "unsubscribe",
        "events": ["EV_TWO", "EV_THREE"],
    }
    socket.reply()
    await asyncio.wait_for(unsub, 1)
    assert socket.sent.empty()
    assert await api.get_all_event_handlers() == {"EV_SHARED": [h2]}


async def test_unsubscribe_from_events_skips_wire_when_empty_or_shared_only(
    connection,
):
    api, socket = connection
    h1, h2 = AsyncMock(), AsyncMock()

    await api.unsubscribe_from_events({})
    assert socket.sent.empty()

    sub = asyncio.create_task(api.subscribe_to_events({"EV_SHARED": h1}))
    await socket.sent.get()
    socket.reply()
    await asyncio.wait_for(sub, 1)
    await api.subscribe_to_events({"EV_SHARED": h2})

    await api.unsubscribe_from_events({"EV_SHARED": h1})
    assert socket.sent.empty()
    assert await api.get_all_event_handlers() == {"EV_SHARED": [h2]}


async def test_unsubscribe_from_events_processes_valid_entries_and_raises_first_error(
    connection,
):
    api, socket = connection
    h1, h2 = AsyncMock(), AsyncMock()

    sub = asyncio.create_task(api.subscribe_to_events({"EV_ONE": h1, "EV_TWO": h2}))
    await socket.sent.get()
    socket.reply()
    await asyncio.wait_for(sub, 1)

    unsub = asyncio.create_task(
        api.unsubscribe_from_events({"NOT_SUBSCRIBED": h1, "EV_ONE": h2, "EV_TWO": h2})
    )
    assert await asyncio.wait_for(socket.sent.get(), 1) == {
        "action": "unsubscribe",
        "events": ["EV_TWO"],
    }
    socket.reply()

    with pytest.raises(EventTypeNotSubscribedError):
        await asyncio.wait_for(unsub, 1)
    assert await api.get_all_event_handlers() == {"EV_ONE": [h1]}

    with pytest.raises(EventHandlerNotSubscribedError):
        await api.unsubscribe_from_events({"EV_ONE": h2})
    assert await api.get_all_event_handlers() == {"EV_ONE": [h1]}


# ---------------------------------------------------------------------------
# Receiver loop, callback isolation, serialization, & cancellation lifecycle
# ---------------------------------------------------------------------------


async def test_events_before_and_after_acknowledgment_are_delivered(connection):
    api, socket = connection
    calls = []
    received = asyncio.Event()

    async def handler(message):
        calls.append(message.data["id"])
        if len(calls) == 2:
            received.set()

    operation = asyncio.create_task(api.subscribe_to_event("AGENT_UPDATED", handler))
    await socket.sent.get()
    socket.event(data={"id": 1})
    socket.reply()
    socket.event(data={"id": 2})
    await asyncio.wait_for(operation, 1)
    await asyncio.wait_for(received.wait(), 1)
    assert calls == [1, 2]


@pytest.mark.parametrize("error_type", [ValueError, asyncio.CancelledError])
async def test_callback_failure_does_not_stop_dispatch_or_control_replies(
    connection, error_type
):
    api, socket = connection
    called = asyncio.Event()
    cause = error_type("callback failed")

    async def broken(_message):
        raise cause

    async def healthy(_message):
        called.set()

    await _subscribe(api, socket, broken)
    await api.subscribe_to_event("AGENT_UPDATED", healthy)
    socket.event()
    await asyncio.wait_for(called.wait(), 1)
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    socket.reply(["AGENT_UPDATED"])
    assert await asyncio.wait_for(request, 1) == ["AGENT_UPDATED"]
    assert api.callback_error is cause
    assert api.connected and api.running


async def test_blocked_callback_does_not_block_control_replies(connection):
    api, socket = connection
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked(_message):
        entered.set()
        await release.wait()

    await _subscribe(api, socket, blocked)
    socket.event()
    await asyncio.wait_for(entered.wait(), 1)
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    socket.reply(["AGENT_UPDATED"])
    assert await asyncio.wait_for(request, 1) == ["AGENT_UPDATED"]
    release.set()


async def test_callback_can_make_its_own_control_request(connection):
    api, socket = connection
    result = asyncio.get_running_loop().create_future()

    async def handler(_message):
        result.set_result(await api.get_all_events())

    await _subscribe(api, socket, handler)
    socket.event()
    assert await socket.sent.get() == {"action": "get_all_events"}
    socket.reply(["AGENT_UPDATED"])
    assert await asyncio.wait_for(result, 1) == ["AGENT_UPDATED"]


@pytest.mark.parametrize(
    "frame",
    [
        OSError("connection lost"),
        {},
        [],
        {"type": "response", "success": False, "errors": "bad"},
    ],
)
async def test_receiver_failure_wakes_pending_and_future_requests(connection, frame):
    api, socket = connection
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    socket.incoming.put_nowait(frame)
    with pytest.raises(WebsocketsEventsReceiverError) as raised:
        await asyncio.wait_for(request, 1)
    with pytest.raises(WebsocketsEventsReceiverError):
        await asyncio.wait_for(api.wait_until_disconnected(), 1)
    with pytest.raises(WebsocketsEventsReceiverError):
        await asyncio.wait_for(api.get_all_events(), 1)
    assert not api.connected and not api.running
    if not isinstance(frame, OSError):
        assert isinstance(
            raised.value.__cause__, InvalidServerWebsocketAPIResponseError
        )


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        # The server died or the network dropped: no close frame at all.
        (
            lambda: ConnectionClosedError(None, None),
            WebsocketsEventsConnectionLostError,
        ),
        (lambda: ConnectionResetError("reset"), WebsocketsEventsConnectionLostError),
        (
            lambda: ConnectionClosedOK(Close(1000, ""), Close(1000, ""), True),
            WebsocketsEventsConnectionLostError,
        ),
        (
            lambda: ConnectionClosedError(Close(1001, ""), Close(1001, ""), True),
            WebsocketsEventsConnectionLostError,
        ),
        # What the server closes with when the session or its permission is revoked.
        (
            lambda: ConnectionClosedError(Close(1008, ""), Close(1008, ""), True),
            WebsocketsEventsAccessRevokedError,
        ),
    ],
)
@pytest.mark.parametrize("phase", ["receiving", "sending"])
async def test_a_closed_connection_reports_why_it_closed(
    connection, failure, expected, phase
):
    api, socket = connection
    cause = failure()
    if phase == "sending":
        socket.send = AsyncMock(side_effect=cause)
        with pytest.raises(expected) as raised:
            await asyncio.wait_for(api.get_all_events(), 1)
    else:
        socket.incoming.put_nowait(cause)
        with pytest.raises(expected) as raised:
            await asyncio.wait_for(api.wait_until_disconnected(), 1)
    assert raised.value.__cause__ is cause
    with pytest.raises(expected):
        await asyncio.wait_for(api.wait_until_disconnected(), 1)
    assert not api.connected and not api.running


async def test_cancelled_exchange_closes_before_any_later_request(connection):
    api, socket = connection
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(request, 1)
    socket.reply(["ASSET_DELETED"])
    with pytest.raises(WebsocketsEventsReceiverError):
        await api.get_all_events()
    assert socket.closed
    assert socket.sent.empty()


async def test_concurrent_requests_are_serialized_through_their_replies(connection):
    api, socket = connection
    first = asyncio.create_task(api.get_all_events())
    second = asyncio.create_task(api.get_subscribed_events())
    assert await socket.sent.get() == {"action": "get_all_events"}
    assert socket.sent.empty()
    socket.reply(["ASSET_CREATED"])
    assert await socket.sent.get() == {"action": "get_subscribed_events"}
    socket.reply(["ASSET_UPDATED"])
    assert await first == ["ASSET_CREATED"]
    assert await second == ["ASSET_UPDATED"]


@pytest.mark.parametrize("subscriber_count", [1, 2])
async def test_unknown_callback_cannot_remove_real_subscribers(
    connection, subscriber_count
):
    api, socket = connection
    handler = AsyncMock()
    await _subscribe(api, socket, handler)
    if subscriber_count == 2:
        await api.subscribe_to_event("AGENT_UPDATED", AsyncMock())
    before = list(await api.get_event_handlers_by_event_type("AGENT_UPDATED"))
    with pytest.raises(EventHandlerNotSubscribedError):
        await api.unsubscribe_from_event("AGENT_UPDATED", AsyncMock())
    assert (await api.get_event_handlers_by_event_type("AGENT_UPDATED")) == before
    assert socket.sent.empty()


async def test_disconnect_ends_wait_until_disconnected_without_error(connection):
    api, socket = connection
    waiter = asyncio.create_task(api.wait_until_disconnected())
    await api.disconnect()
    assert await asyncio.wait_for(waiter, 1) is None
    assert socket.closed


async def test_requests_after_disconnect_raise_not_connected(connection):
    api, socket = connection
    await api.disconnect()
    with pytest.raises(WebsocketsAPINotConnectedError):
        await api.get_all_events()
    assert socket.sent.empty()


async def test_requests_before_connect_raise_not_connected():
    api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)
    await api.disconnect()
    with pytest.raises(WebsocketsAPINotConnectedError):
        await api.get_all_events()


async def test_close_after_a_failure_still_reports_the_failure(connection):
    api, socket = connection
    waiter = asyncio.create_task(api.wait_until_disconnected())
    socket.incoming.put_nowait(OSError("connection lost"))
    with pytest.raises(WebsocketsEventsReceiverError):
        await asyncio.wait_for(waiter, 1)
    await api.disconnect()
    with pytest.raises(WebsocketsEventsConnectionLostError):
        await api.wait_until_disconnected()


async def test_cancelled_exchange_preserves_cancellation_if_socket_close_fails(
    connection,
):
    api, socket = connection
    socket.close = AsyncMock(side_effect=OSError("close failed"))
    operation = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    operation.cancel()
    with pytest.raises(asyncio.CancelledError) as raised:
        await operation
    assert "close failed" in raised.value.__notes__[0]
    assert not api.connected and not api.running


async def test_reconnecting_after_a_receiver_failure_starts_afresh(connection):
    api, socket = connection
    calls = []
    delivered = asyncio.Event()

    async def handler(message):
        calls.append(message.data["id"])
        delivered.set()

    await _subscribe(api, socket, handler)
    socket.incoming.put_nowait(OSError("connection lost"))
    with pytest.raises(WebsocketsEventsReceiverError):
        await asyncio.wait_for(api.wait_until_disconnected(), 1)
    stale_dispatcher = api._dispatcher_task

    await api.connect(
        SimpleNamespace(
            issue_websocket_ticket=AsyncMock(
                return_value=WebsocketTicketModel(
                    ticket="next", time_to_live_seconds=30
                )
            )
        )
    )

    # The failed connection's dispatcher is gone, and so are its subscriptions: the new
    # connection has none, so subscribing again goes over the wire.
    assert stale_dispatcher.done()
    assert await api.get_all_event_handlers() == {}
    await _subscribe(api, socket, handler)
    socket.event(data={"id": 1})
    await asyncio.wait_for(delivered.wait(), 1)
    assert calls == [1]


def _ticket_rest_api(ticket: str) -> SimpleNamespace:
    return SimpleNamespace(
        issue_websocket_ticket=AsyncMock(
            return_value=WebsocketTicketModel(ticket=ticket, time_to_live_seconds=30)
        )
    )


async def test_a_handler_that_reconnects_leaves_only_the_new_dispatcher(connection):
    api, socket = connection
    in_handler = asyncio.Event()
    release = asyncio.Event()

    async def reconnecting(_message):
        in_handler.set()
        await release.wait()
        await api.connect(_ticket_rest_api("next"))

    await _subscribe(api, socket, reconnecting)
    socket.event()
    await asyncio.wait_for(in_handler.wait(), 1)
    stale_dispatcher = api._dispatcher_task
    socket.incoming.put_nowait(OSError("connection lost"))
    with pytest.raises(WebsocketsEventsReceiverError):
        await asyncio.wait_for(api.wait_until_disconnected(), 1)

    release.set()
    await asyncio.wait_for(asyncio.wait([stale_dispatcher]), 1)

    assert api.connected
    assert api._dispatcher_task is not stale_dispatcher
    assert not api._dispatcher_task.done()


# ---------------------------------------------------------------------------
# Async context manager lifecycle
# ---------------------------------------------------------------------------


def test_events_api_inherits_host_and_port_from_rest_api_and_allows_overrides():
    rest_api = _FakeRestAPI(remote_host="10.0.0.5", remote_port=8443)

    inherited = WebsocketsEventsAPI(rest_api=rest_api)
    assert (inherited.remote_host, inherited.remote_port) == ("10.0.0.5", 8443)

    overridden = WebsocketsEventsAPI(
        remote_host="127.0.0.1", remote_port=9999, rest_api=rest_api
    )
    assert (overridden.remote_host, overridden.remote_port) == ("127.0.0.1", 9999)

    with pytest.raises(TypeError):
        WebsocketsEventsAPI()

    with pytest.raises(TypeError):
        WebsocketsEventsAPI(remote_host="127.0.0.1")


async def test_events_api_async_context_manager_requires_rest_api():
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    with pytest.raises(ValueError, match="RestAPI"):
        async with events_api:
            raise AssertionError("unreachable")

    assert not events_api.connected
    assert not events_api.running


async def test_events_api_async_context_manager_connects_and_disconnects(monkeypatch):
    socket = FakeControlSocket()
    connect_urls: list[str] = []

    async def fake_ws_connect(url: str, **_kwargs):
        connect_urls.append(url)
        return socket

    monkeypatch.setattr(
        websockets_events_api_module.websockets, "connect", fake_ws_connect
    )
    rest_api = _FakeRestAPI(remote_host="10.0.0.5", remote_port=8443)

    async with WebsocketsEventsAPI(rest_api=rest_api) as events_api:
        assert events_api.connected
        assert events_api.running
        assert connect_urls == ["ws://10.0.0.5:8443/api/ws/events?ticket=ticket-1"]
        request = asyncio.create_task(events_api.get_all_events())
        assert await socket.sent.get() == {"action": "get_all_events"}
        socket.reply(["AGENT_UPDATED"])
        assert await asyncio.wait_for(request, 1) == ["AGENT_UPDATED"]

    assert not events_api.connected
    assert not events_api.running
    assert socket.closed


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_events_api_async_context_manager_disconnects_on_body_error(
    monkeypatch, error_type
):
    socket = FakeControlSocket()
    monkeypatch.setattr(
        websockets_events_api_module.websockets,
        "connect",
        AsyncMock(return_value=socket),
    )
    cause = error_type("boom")

    with pytest.raises(error_type) as raised:
        async with WebsocketsEventsAPI(rest_api=_FakeRestAPI()) as events_api:
            raise cause

    assert raised.value is cause
    assert not events_api.connected
    assert not events_api.running
    assert socket.closed


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_events_api_async_context_manager_preserves_body_error_if_close_fails(
    monkeypatch, error_type
):
    socket = FakeControlSocket()
    socket.close = AsyncMock(side_effect=OSError("close failed"))
    monkeypatch.setattr(
        websockets_events_api_module.websockets,
        "connect",
        AsyncMock(return_value=socket),
    )
    cause = error_type("boom")

    with pytest.raises(error_type) as raised:
        async with WebsocketsEventsAPI(rest_api=_FakeRestAPI()) as events_api:
            raise cause

    assert raised.value is cause
    assert any(
        "close failed" in note for note in getattr(raised.value, "__notes__", ())
    )
    assert not events_api.connected
    assert not events_api.running


async def test_events_api_async_context_manager_raises_close_error_on_normal_exit(
    monkeypatch,
):
    socket = FakeControlSocket()
    socket.close = AsyncMock(side_effect=OSError("close failed"))
    monkeypatch.setattr(
        websockets_events_api_module.websockets,
        "connect",
        AsyncMock(return_value=socket),
    )

    with pytest.raises(OSError, match="close failed"):
        async with WebsocketsEventsAPI(rest_api=_FakeRestAPI()) as events_api:
            assert events_api.connected

    assert not events_api.connected
    assert not events_api.running


async def test_events_api_async_context_manager_can_be_reentered_with_fresh_tickets(
    monkeypatch,
):
    sockets: list[FakeControlSocket] = []
    connect_urls: list[str] = []

    async def fake_ws_connect(url: str, **_kwargs):
        connect_urls.append(url)
        socket = FakeControlSocket()
        sockets.append(socket)
        return socket

    monkeypatch.setattr(
        websockets_events_api_module.websockets, "connect", fake_ws_connect
    )
    rest_api = _FakeRestAPI()
    events_api = WebsocketsEventsAPI(rest_api=rest_api)

    async with events_api as first:
        assert first is events_api
        assert events_api.connected

    async with events_api as second:
        assert second is events_api
        assert events_api.connected

    assert not events_api.connected
    assert rest_api.issued_tickets == ["ticket-1", "ticket-2"]
    assert [_ticket_in(url) for url in connect_urls] == ["ticket-1", "ticket-2"]
    assert len(sockets) == 2
    assert all(socket.closed for socket in sockets)


async def test_events_api_async_context_manager_propagates_connect_failure(
    fake_connect,
):
    fake_connect()
    rest_api = _FakeRestAPI(error_to_raise=ClientConnectionError("connection refused"))
    events_api = WebsocketsEventsAPI(rest_api=rest_api)

    with pytest.raises(WebsocketsAPIFailedToObtainTicketError):
        async with events_api:
            raise AssertionError("unreachable")

    assert not events_api.connected
    assert not events_api.running


async def test_a_large_event_arrives_and_no_proxy_is_used(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1")
    # The library refuses a message of more than 1 MiB by default.
    output = "x" * (2 * 1024 * 1024)

    async def serve_events(socket):
        await socket.recv()
        await socket.send(
            json.dumps(
                {"type": "response", "success": True, "message": "OK", "data": None}
            )
        )
        await socket.send(
            json.dumps(
                {
                    "type": "event",
                    "event_type": "AGENT_TASK_COMPLETED",
                    "message": "Completed",
                    "data": {"output": output},
                }
            )
        )
        await socket.wait_closed()

    received: asyncio.Queue = asyncio.Queue()
    async with websockets.serve(serve_events, "127.0.0.1", 0) as server:
        events_api = WebsocketsEventsAPI(
            remote_host="127.0.0.1",
            remote_port=next(iter(server.sockets)).getsockname()[1],
        )
        await events_api.connect(rest_api=_FakeRestAPI())
        try:
            await events_api.subscribe_to_events({"AGENT_TASK_COMPLETED": received.put})
            event = await asyncio.wait_for(received.get(), 5)
        finally:
            await events_api.disconnect()
    assert event.data == {"output": output}
