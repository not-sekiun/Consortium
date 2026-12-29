# Events Client (`WebsocketsEventsAPI`)

`WebsocketsEventsAPI` wraps `/api/ws/events`. Every handshake requires a fresh single-use
ticket minted from `POST /api/ws/tickets` via a connected `RestAPI` instance. You can
construct `WebsocketsEventsAPI` in two ways depending on how you manage its lifecycle:

- **With `rest_api`** (`WebsocketsEventsAPI(rest_api=rest_api)`): binds the client to a
  `RestAPI` instance so you can use `async with` for automatic connect, receiver startup,
  and error-safe disconnect.
- **Directly without `rest_api`** (`WebsocketsEventsAPI(remote_host=..., remote_port=...)`):
  constructs the client independently of authentication so you can manage `connect()` and
  `disconnect()` manually.

Event handlers are async functions accepting a validated `EventMessageModel`.

## Using `async with` (with `rest_api`)

Pass a connected `RestAPI` instance to `WebsocketsEventsAPI(rest_api=rest_api)` and enter
it with `async with`. `remote_host` and `remote_port` are inherited from `rest_api`
automatically (and can still be passed explicitly to override them):

```python
import asyncio

from consortium.api.events import WebsocketsEventsAPI
from consortium.api.models.enums import EventType
from consortium.api.models.event_models import EventMessageModel
from consortium.api.rest import RestAPI


async def on_agent_registered(event: EventMessageModel) -> None:
    print(f"[{event.event_type}] {event.message} -> {event.data}")


async def main() -> None:
    async with (
        RestAPI(
            username="admin",
            password="admin",
            remote_host="127.0.0.1",
            remote_port=9999,
        ) as rest_api,
        WebsocketsEventsAPI(rest_api=rest_api) as events_api,
    ):
        await events_api.subscribe_to_event(
            event_type=EventType.AGENT_REGISTERED,
            event_handler=on_agent_registered,
        )
        await events_api.wait_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
```

Because `rest_api` is entered before `WebsocketsEventsAPI(rest_api=rest_api)` is
constructed, the events WebSocket automatically tears down before `rest_api` logs out,
and any failure during the WebSocket handshake still disconnects `rest_api`.

## Events your role cannot read

Subscribing to an event requires
[permission to read its object](../../server-usage/roles-and-permissions.md#events-websocket-api).
`subscribe_to_event()` and `subscribe_to_events()` raise
`WebsocketsEventsErrorResponseError` if one of the events is forbidden, and subscribe to
none of them. To continue without the forbidden events, use
`subscribe_to_permitted_events()`, which returns the handlers it subscribed.

The server sends `USER_UPDATED` when your permissions change. Call
`update_permitted_subscriptions()` from its handler to subscribe to the events you can now
read and unsubscribe from those you no longer can.

## Direct construction (without `rest_api`)

You can also construct `WebsocketsEventsAPI` directly with `remote_host` and `remote_port`
and supply a connected `RestAPI` later when calling `connect(rest_api=...)`:

```python
import asyncio

from consortium.api.events import WebsocketsEventsAPI
from consortium.api.models.enums import EventType
from consortium.api.models.event_models import EventMessageModel
from consortium.api.rest import RestAPI


async def on_agent_registered(event: EventMessageModel) -> None:
    print(f"[{event.event_type}] {event.message} -> {event.data}")


async def main() -> None:
    rest_api = RestAPI(
        username="admin",
        password="admin",
        remote_host="127.0.0.1",
        remote_port=9999,
    )
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    await rest_api.connect()
    try:
        await events_api.connect(rest_api=rest_api)
        try:
            await events_api.subscribe_to_event(
                event_type=EventType.AGENT_REGISTERED,
                event_handler=on_agent_registered,
            )
            await events_api.wait_until_disconnected()
        finally:
            await events_api.disconnect()
    finally:
        await rest_api.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
```

## Differences between the two approaches

| Aspect | `WebsocketsEventsAPI(rest_api=rest_api)` | `WebsocketsEventsAPI(remote_host=..., remote_port=...)` |
|---|---|---|
| **Host and port** | Inherited automatically from `rest_api` (optional explicit `remote_host` / `remote_port` override them). | Must be passed explicitly to the constructor. |
| **TLS settings** | Inherited automatically from `rest_api` (optional explicit `use_tls` / `tls_ca_file` override them). | Must be passed explicitly to the constructor. TLS is off otherwise. |
| **`async with` support** | Supported: `__aenter__` calls `connect()` using the bound `rest_api`, and `__aexit__` calls `disconnect()` even on error (preserving the original exception with any disconnect failure attached as a note). | Not supported without a `rest_api`: entering with `async with` (or calling `connect()` with no arguments) raises `ValueError`. |
| **Lifecycle management** | Scoped automatically to the `async with` block; re-entering the same instance mints a fresh ticket on each entry. | Managed explicitly via `await events_api.connect(rest_api=rest_api)` and `await events_api.disconnect()` (e.g., inside `try`/`finally` or custom session teardown). |
| **Coupling to `RestAPI`** | Bound to a `RestAPI` instance at construction time (though passing `rest_api=...` to `connect()` still overrides it for that call). | Decoupled at construction time: useful for long-lived objects (such as a client session) created before login or reconnecting later with a different `RestAPI` instance. |

In both modes, `connect()` starts receiving and dispatching events, and mints a fresh
single-use ticket from `POST /api/ws/tickets` on every connection attempt so tickets are
never reused across reconnects. `wait_until_disconnected()` returns normally when
you close the connection with `disconnect()`. If the connection fails first, it
raises `WebsocketsEventsReceiverError` or one of its subclasses (see
[Handling Errors](handling-errors.md#events-client)). For a
malformed server frame, the underlying `InvalidServerWebsocketAPIResponseError` is
available as the receiver error's `__cause__`.
