import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import consortium.client.client_websockets_events_api as websocket_module
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.exceptions.websockets_api_exceptions import (
    EventHandlerNotSubscribedError,
    InvalidServerWebsocketAPIResponseError,
    ServerWebsocketsAPIErrorResponseError,
    WebsocketsAPIReceiverError,
)

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = asyncio.Queue()
        self.closed = False

    async def recv(self):
        frame = await self.incoming.get()
        if isinstance(frame, BaseException):
            raise frame
        return json.dumps(frame)

    async def send(self, frame):
        await self.sent.put(json.loads(frame))

    async def close(self):
        self.closed = True

    def reply(self, data=None):
        self.incoming.put_nowait(
            {"type": "response", "success": True, "message": "OK", "data": data}
        )

    def event(self, name="CHANGED", data=None):
        self.incoming.put_nowait(
            {
                "type": "event",
                "event_type": name,
                "message": "Changed",
                "data": data or {},
            }
        )


@pytest.fixture
async def connection(monkeypatch):
    socket = Socket()
    monkeypatch.setattr(
        websocket_module.websockets, "connect", AsyncMock(return_value=socket)
    )
    api = WebsocketsEventsAPI("localhost", 9999)
    await api.connect(
        SimpleNamespace(
            issue_websocket_ticket=AsyncMock(return_value={"ticket": "ticket"})
        )
    )
    try:
        yield api, socket
    finally:
        await api.close()


async def subscribe(api, socket, handler, event_type="CHANGED"):
    operation = asyncio.create_task(api.subscribe_to_event(event_type, handler))
    assert await socket.sent.get() == {"action": "subscribe", "events": [event_type]}
    socket.reply()
    await asyncio.wait_for(operation, 1)


async def test_events_before_and_after_acknowledgment_are_delivered(connection):
    api, socket = connection
    calls = []
    received = asyncio.Event()

    async def handler(message):
        calls.append(message["data"]["id"])
        if len(calls) == 2:
            received.set()

    operation = asyncio.create_task(api.subscribe_to_event("CHANGED", handler))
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

    await subscribe(api, socket, broken)
    await api.subscribe_to_event("CHANGED", healthy)
    socket.event()
    await asyncio.wait_for(called.wait(), 1)
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    socket.reply(["CHANGED"])
    assert await asyncio.wait_for(request, 1) == ["CHANGED"]
    assert api.callback_error is cause
    assert api.connected and api.running


async def test_blocked_callback_does_not_block_control_replies(connection):
    api, socket = connection
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked(_message):
        entered.set()
        await release.wait()

    await subscribe(api, socket, blocked)
    socket.event()
    await asyncio.wait_for(entered.wait(), 1)
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    socket.reply(["CHANGED"])
    assert await asyncio.wait_for(request, 1) == ["CHANGED"]
    release.set()


async def test_callback_can_make_its_own_control_request(connection):
    api, socket = connection
    result = asyncio.get_running_loop().create_future()

    async def handler(_message):
        result.set_result(await api.get_all_events())

    await subscribe(api, socket, handler)
    socket.event()
    assert await socket.sent.get() == {"action": "get_all_events"}
    socket.reply(["CHANGED"])
    assert await asyncio.wait_for(result, 1) == ["CHANGED"]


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
    with pytest.raises(WebsocketsAPIReceiverError):
        await asyncio.wait_for(request, 1)
    with pytest.raises(WebsocketsAPIReceiverError):
        await asyncio.wait_for(api.wait_for_failure(), 1)
    with pytest.raises(WebsocketsAPIReceiverError):
        await asyncio.wait_for(api.get_all_events(), 1)
    assert not api.connected and not api.running
    if not isinstance(frame, OSError):
        assert isinstance(
            api._terminal_error.__cause__, InvalidServerWebsocketAPIResponseError
        )


async def test_cancelled_exchange_closes_before_any_later_request(connection):
    api, socket = connection
    request = asyncio.create_task(api.get_all_events())
    await socket.sent.get()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(request, 1)
    socket.reply(["stale"])
    with pytest.raises(WebsocketsAPIReceiverError):
        await api.get_all_events()
    assert socket.closed
    assert socket.sent.empty()


async def test_concurrent_requests_are_serialized_through_their_replies(connection):
    api, socket = connection
    first = asyncio.create_task(api.get_all_events())
    second = asyncio.create_task(api.get_subscribed_events())
    assert await socket.sent.get() == {"action": "get_all_events"}
    assert socket.sent.empty()
    socket.reply(["FIRST"])
    assert await socket.sent.get() == {"action": "get_subscribed_events"}
    socket.reply(["SECOND"])
    assert await first == ["FIRST"]
    assert await second == ["SECOND"]


@pytest.mark.parametrize("subscriber_count", [1, 2])
async def test_unknown_callback_cannot_remove_real_subscribers(
    connection, subscriber_count
):
    api, socket = connection
    handler = AsyncMock()
    await subscribe(api, socket, handler)
    if subscriber_count == 2:
        await api.subscribe_to_event("CHANGED", AsyncMock())
    before = list(api._event_handlers["CHANGED"])
    with pytest.raises(EventHandlerNotSubscribedError):
        await api.unsubscribe_from_event("CHANGED", AsyncMock())
    assert api._event_handlers["CHANGED"] == before
    assert socket.sent.empty()


async def test_bulk_subscription_failure_rolls_back_prior_acquisitions(connection):
    api, socket = connection
    existing = AsyncMock()
    await subscribe(api, socket, existing, event_type="EXISTING")

    operation = asyncio.create_task(
        api.subscribe_to_events(
            {"EXISTING": AsyncMock(), "FIRST": AsyncMock(), "SECOND": AsyncMock()}
        )
    )
    assert await socket.sent.get() == {
        "action": "subscribe",
        "events": ["FIRST", "SECOND"],
    }
    socket.incoming.put_nowait(
        {
            "type": "response",
            "success": False,
            "errors": [{"code": "REJECTED", "message": "Rejected"}],
        }
    )
    with pytest.raises(ServerWebsocketsAPIErrorResponseError):
        await asyncio.wait_for(operation, 1)
    assert socket.sent.empty()
    assert api._event_handlers == {"EXISTING": [existing]}


async def test_intentional_close_is_not_reported_as_receiver_failure(connection):
    api, socket = connection
    waiter = asyncio.create_task(api.wait_for_failure())
    await api.close()
    assert not waiter.done()
    assert socket.closed
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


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
