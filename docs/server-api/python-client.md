# Python Client (`consortium.api`)

If you are automating Consortium from Python, you do not need to construct raw HTTP or
WebSocket frames by hand. The `consortium.api` package provides the same typed async REST,
Events WebSocket, and Channels WebSocket clients (and shared Pydantic wire models) used
internally by both the interactive client and the agentic harness.

`consortium.api` has no dependency on `consortium.server`, `consortium.framework`, or
`consortium.client`; it only depends on `aiohttp`, `websockets`, `pydantic`, and `loguru`.

## Package structure

| Module                      | Contents                                                                                      |
|-----------------------------|-----------------------------------------------------------------------------------------------|
| [`consortium.api.rest`](../reference/api/rest-api-reference.md) | `RestAPI`: typed async client for the `/api` REST endpoints. |
| [`consortium.api.events`](../reference/api/events-api-reference.md) | `WebsocketsEventsAPI` and `EventHandler`: typed async client for `/api/ws/events`. |
| [`consortium.api.channels`](../reference/api/channels-api-reference.md) | `WebsocketsChannelAPI`: async client for a channel WebSocket at `/api/ws/channels/{channel_id}`. |
| [`consortium.api.models`](../reference/api/python-client-overview.md#models-and-enums) | Shared Pydantic wire models and enums for requests, responses and events. |
| [`consortium.api.exceptions`](../reference/api/exceptions-reference.md) | Typed exception hierarchy rooted at `ConsortiumAPIError`. |

## Using `RestAPI`

`RestAPI` authenticates with `/api/login`, manages the `aiohttp.ClientSession` and Bearer
token, and validates every response against the Pydantic wire models in
`consortium.api.models`. Pass passwords as plain strings. The client masks the one it logs
in with, so its `repr()` never shows it.

Use `RestAPI` as an async context manager to automatically log in on entry and disconnect
(log out and close the underlying HTTP session) on exit, even if an error is raised inside
the block:

```python
import asyncio

from consortium.api.rest import RestAPI


async def main() -> None:
    async with RestAPI(
        username="admin",
        password="admin",
        remote_host="127.0.0.1",
        remote_port=9999,
    ) as rest_api:
        release = await rest_api.get_server_release()
        print(f"Connected to Consortium {release.version} ({release.codename})")

        agents = await rest_api.get_all_agents()
        for agent in agents:
            print(agent.agent_id, agent.name, agent.status)


if __name__ == "__main__":
    asyncio.run(main())
```

The client does not escape the text it returns, such as the name of an agent. Handle it as
your program needs before you show it: see
[Text is returned unescaped](server-api-overview.md#text-is-returned-unescaped).

Most `RestAPI` methods return the matching wire model (for example `ReleaseModel`,
`list[AgentModel]`, `ListenerModel`, `TaskModel`, `UserAccountModel`, `RoleModel`,
`AssetModel`, `ArtifactModel`, `PayloadModel`). There are two exceptions:

- **Delete and action methods** that have no response payload (for example
  `delete_asset_by_resource_id`, `delete_artifact_by_resource_id`,
  `delete_payload_by_resource_id`) return `None`.
- **Download methods** (`download_asset_by_resource_id`,
  `download_artifact_by_resource_id`, `download_payload_by_resource_id`) are synchronous
  methods that return an `AsyncGenerator[bytes]` streaming chunks from the server rather
  than buffering the whole file in memory:

```python
with open("downloaded.bin", "wb") as output_file:
    async for chunk in rest_api.download_artifact_by_resource_id(
        resource_id=artifact_id,
        maximum_chunk_size=65536,
    ):
        output_file.write(chunk)
```

If an exception is raised inside the `async with` block and disconnecting also fails, the
original exception is preserved with the disconnect failure attached as a note.

If you need to manage the lifecycle manually across a longer-lived object, call
`await rest_api.connect()` and `await rest_api.disconnect()` explicitly. `disconnect()`
logs the session out on the server when it can, and always discards the local session, so
it is safe to call when the server is unreachable or the client never logged in.

### Connecting over TLS

For a server set up for [HTTPS](../server-usage/server-configuration.md#https), pass
`use_tls=True`. The client uses the system trust store by default. To use a private
CA bundle or the server's self-signed public certificate instead, pass its PEM path
as `tls_ca_file`.

```python
async with (
    RestAPI(
        username="admin",
        password="admin",
        remote_host="10.0.0.5",
        remote_port=9999,
        use_tls=True,
        tls_ca_file="server.pem",
    ) as rest_api,
    WebsocketsEventsAPI(rest_api=rest_api) as events_api,
):
    ...
```

`WebsocketsEventsAPI` inherits both settings from a `RestAPI` supplied to its
constructor. Passing `rest_api` later to `connect()` supplies the ticket only.
In that case, specify the TLS settings on the WebSocket constructor too.

`RestAPI.connect()` raises `RestAPITLSError` for an untrusted certificate, a hostname
mismatch, an unreadable certificate file or a CA file supplied with TLS disabled.
`WebsocketsEventsAPI.connect()` reports certificate failures during the WebSocket
handshake as `WebsocketsAPIFailedToConnectError`. Neither client retries in plaintext.

!!! warning
    With `use_tls` left at `False`, the username and password are sent unencrypted, even to a
    server that only accepts HTTPS.

## Using `WebsocketsEventsAPI`

`WebsocketsEventsAPI` wraps `/api/ws/events`. Every handshake requires a fresh single-use
ticket minted from `POST /api/ws/ticket` via a connected `RestAPI` instance. You can
construct `WebsocketsEventsAPI` in two ways depending on how you manage its lifecycle:

- **With `rest_api`** (`WebsocketsEventsAPI(rest_api=rest_api)`): binds the client to a
  `RestAPI` instance so you can use `async with` for automatic connect, receiver startup,
  and error-safe disconnect.
- **Directly without `rest_api`** (`WebsocketsEventsAPI(remote_host=..., remote_port=...)`):
  constructs the client independently of authentication so you can manage `connect()` and
  `disconnect()` manually.

Event handlers are async functions accepting a validated `EventMessageModel`.

### Using `async with` (with `rest_api`)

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

### Direct construction (without `rest_api`)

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

### Differences between the two approaches

| Aspect | `WebsocketsEventsAPI(rest_api=rest_api)` | `WebsocketsEventsAPI(remote_host=..., remote_port=...)` |
|---|---|---|
| **Host and port** | Inherited automatically from `rest_api` (optional explicit `remote_host` / `remote_port` override them). | Must be passed explicitly to the constructor. |
| **TLS settings** | Inherited automatically from `rest_api` (optional explicit `use_tls` / `tls_ca_file` override them). | Must be passed explicitly to the constructor. TLS is off otherwise. |
| **`async with` support** | Supported: `__aenter__` calls `connect()` using the bound `rest_api`, and `__aexit__` calls `disconnect()` even on error (preserving the original exception with any disconnect failure attached as a note). | Not supported without a `rest_api`: entering with `async with` (or calling `connect()` with no arguments) raises `ValueError`. |
| **Lifecycle management** | Scoped automatically to the `async with` block; re-entering the same instance mints a fresh ticket on each entry. | Managed explicitly via `await events_api.connect(rest_api=rest_api)` and `await events_api.disconnect()` (e.g., inside `try`/`finally` or custom session teardown). |
| **Coupling to `RestAPI`** | Bound to a `RestAPI` instance at construction time (though passing `rest_api=...` to `connect()` still overrides it for that call). | Decoupled at construction time: useful for long-lived objects (such as a client session) created before login or reconnecting later with a different `RestAPI` instance. |

In both modes, `connect()` starts receiving and dispatching events, and mints a fresh
single-use ticket from `POST /api/ws/ticket` on every connection attempt so tickets are
never reused across reconnects. `wait_until_disconnected()` returns normally when
you close the connection with `disconnect()`. If the connection fails first, it
raises `WebsocketsEventsReceiverError` or one of its subclasses (see below). For a
malformed server frame, the underlying `InvalidServerWebsocketAPIResponseError` is
available as the receiver error's `__cause__`.

## Using `WebsocketsChannelAPI`

`WebsocketsChannelAPI` attaches to a single open channel (see the
[Channels WebSocket API overview](channels-websocket-api/channels-websocket-api-overview.md)
for channel concepts and lifecycle). Pass a connected `RestAPI` instance (used to mint
single-use tickets and inherit host, port, and TLS settings) along with the target
`channel_id`, such as one from a task's `channels` mapping:

```python
import asyncio
import codecs

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.rest import RestAPI


async def main() -> None:
    async with RestAPI(
        username="admin",
        password="admin",
        remote_host="127.0.0.1",
        remote_port=9999,
    ) as rest_api:
        task = await rest_api.get_agent_task_by_task_id(task_id="<task_id>")
        stdout = task.channels["stdout"]
        async with WebsocketsChannelAPI(
            rest_api=rest_api, channel_id=stdout.channel_id
        ) as channel:
            # A TEXT channel may split a multi-byte UTF-8 character across messages.
            decoder = codecs.getincrementaldecoder("utf-8")()
            async for message in channel:
                print(decoder.decode(message), end="")
            print(decoder.decode(b"", final=True))


asyncio.run(main())
```

| Method | Description |
|---|---|
| `async for message in channel` | Yields each message as `bytes` until the server closes the outbound direction |
| `await channel.receive()` | Returns the next complete message as `bytes`, or `None` once the server closes the outbound direction |
| `await channel.send(message)` | Sends one binary message; waits if the server has not yet granted enough credit |
| `await channel.end()` | Closes the client's inbound direction while remaining attached to receive any remaining output |
| `await channel.disconnect()` | Detaches and leaves the channel open for another client (called automatically on exiting `async with`) |

When using a `BIDIRECTIONAL` channel, send and receive in separate asyncio tasks:
`send()` may block waiting for server-side credit while the server is blocked waiting for
the client to drain outbound messages.

If the server closes the connection abnormally, these methods raise
`WebsocketsChannelClosedError` with the close code in `.close_code` (for example `4409`
when another client is already attached). Calling `send()` or `end()` on a channel that
does not accept input (or whose input has already ended) raises
`WebsocketsChannelInputNotAcceptedError`.

## Error handling

The client defines the following exception hierarchy in `consortium.api.exceptions`.
Incorrect usage can also raise built-in exceptions, such as `ValueError` when
`connect()` has no REST client to obtain a ticket from.

- `ConsortiumAPIError`
    - `RestAPIError`
        - `InvalidRestAPIPathParameterError` (also a `ValueError`) if a URL path argument is not a single segment
        - `RestAPIAuthenticationError`
            - `InvalidRestAPICredentialsError`
            - `RestAPIAlreadyLoggedInError`
            - `RestAPINotLoggedInError`
        - `RestAPIConnectionError`: transport failure or timeout
            - `RestAPITLSError`: the server's certificate is not trusted, or the TLS settings are unusable
        - `RestAPIOperationError`: structured HTTP error response carrying `.status_code`, `.code`, `.message`, and `.detail`
        - `RestAPIProtocolError`: response failed wire model validation or did not match the server protocol
            - `InvalidServerRestAPILoginResponseError`
    - `WebsocketsAPIError`
        - `WebsocketsAPIConnectionError`
            - `WebsocketsAPIFailedToObtainTicketError`
            - `WebsocketsAPITicketRejectedError`
            - `WebsocketsAPIFailedToConnectError`
            - `WebsocketsEventsReceiverError`: the connection failed after it was made
                - `WebsocketsEventsConnectionLostError`: the connection dropped or the server closed it
                - `WebsocketsEventsAccessRevokedError`: the server closed the connection because the session or its `USE_EVENTS_WEBSOCKET` permission was revoked
            - `WebsocketsAPIAlreadyConnectedError`
            - `WebsocketsAPINotConnectedError`
        - `InvalidServerWebsocketAPIResponseError`
        - `WebsocketsEventsErrorResponseError`
        - `InvalidEventTypeError`
        - `EventHandlerNotSubscribedError`
        - `EventTypeNotSubscribedError`
        - `WebsocketsChannelClosedError`: a channel connection closed abnormally, carrying `.close_code`
        - `WebsocketsChannelInputNotAcceptedError`: the channel takes no input, or it was already ended

Every method in the [`RestAPI` reference](../reference/api/rest-api-reference.md) states
the permission it requires and the `RestAPIOperationError` status and `code` values
specific to it. Errors every call can return (401 `UNAUTHORIZED_ERROR` for a session that
was logged out, 403 `FORBIDDEN_ERROR` for a missing permission) are described once on the
`RestAPI` class. Branch on `code` rather than on the message, which is meant for people:

```python
from consortium.api.exceptions import RestAPIOperationError

try:
    await rest_api.start_listener_by_listener_id(listener_id=listener_id)
except RestAPIOperationError as exc:
    if exc.code != "LISTENER_ALREADY_RUNNING_ERROR":
        raise
```

## Logging

`consortium.api` disables its own `loguru` logging by default so importing and calling
the clients will not write to `stderr` in scripts or applications. That covers `RestAPI`
request logs (`DEBUG`, never bodies), `WebsocketsEventsAPI` message logs (`DEBUG`,
including full event payloads), and event-handler exceptions (`ERROR`, also stored in
`events_api.callback_error`).

To opt in to transport logs, call `logger.enable("consortium.api")` **after** importing
`consortium.api` (the first import disables logging, which would undo an earlier
`enable()`):

```python
from loguru import logger

from consortium.api.rest import RestAPI  # imported before enabling logging

logger.enable("consortium.api")
```

By default, `loguru` writes `DEBUG` and above to `stderr`. To send logs elsewhere or
filter to a higher level, configure a sink on `logger` with `logger.add(...)`.
