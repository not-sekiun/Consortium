# Python Client (`consortium.api`)

If you are automating Consortium from Python, you do not need to construct raw HTTP or
WebSocket frames by hand. The `consortium.api` package provides the same typed async
clients (and shared Pydantic wire models) used internally by both the interactive client
and the agentic harness.

`consortium.api` has no dependency on `consortium.server`, `consortium.framework`, or
`consortium.client`; it only depends on `aiohttp`, `websockets`, `pydantic`, and `loguru`.

## Choosing a client

| To | Use | Reference |
|---|---|---|
| Read and change anything on the server | [`RestAPI`](rest-client.md) | [`consortium.api.rest`](../../reference/api/rest-api-reference.md) |
| React to events as they happen | [`WebsocketsEventsAPI`](events-client.md) | [`consortium.api.events`](../../reference/api/events-api-reference.md) |
| Exchange data with a running task | [`WebsocketsChannelAPI`](channel-client.md) | [`consortium.api.channels`](../../reference/api/channels-api-reference.md) |

Start with `RestAPI`: it logs in, and both WebSocket clients get the single-use ticket for
each of their connections from it. All three connect on entering `async with` and
disconnect on leaving it.

They share the models and enums in
[`consortium.api.models`](../../reference/api/python-client-overview.md#models-and-enums),
and their errors all derive from `ConsortiumAPIError`: see
[Handling Errors](handling-errors.md).

## Connecting over TLS

For a server set up for [HTTPS](../../server-usage/server-configuration.md#https), pass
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
`WebsocketsChannelAPI` always uses the settings of its `RestAPI`.

`RestAPI.connect()` raises `RestAPITLSError` for an untrusted certificate, a hostname
mismatch, an unreadable certificate file or a CA file supplied with TLS disabled.
The WebSocket clients' `connect()` reports certificate failures during the handshake as
`WebsocketsAPIFailedToConnectError`. No client retries in plaintext.

!!! warning
    With `use_tls` left at `False`, the username and password are sent unencrypted, even to a
    server that only accepts HTTPS.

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
