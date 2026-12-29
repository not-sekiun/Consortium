# Handling Errors

Every error the clients define is in `consortium.api.exceptions` and derives from
`ConsortiumAPIError`. Each client has a base class of its own:

| Base class | Raised by |
|---|---|
| `RestAPIError` | `RestAPI` |
| `WebsocketsAPIError` | Both WebSocket clients |
| `WebsocketsEventsAPIError` | Only `WebsocketsEventsAPI` |
| `WebsocketsChannelAPIError` | Only `WebsocketsChannelAPI` |

The last two derive from `WebsocketsAPIError`. Incorrect usage can also raise built-in
exceptions, such as `ValueError` when `connect()` has no REST client to obtain a ticket
from.

## REST client

- `RestAPIError`
    - `InvalidRestAPIPathParameterError` (also a `ValueError`): a URL path argument is not a single segment
    - `RestAPIAuthenticationError`
        - `InvalidRestAPICredentialsError`
        - `RestAPIAlreadyLoggedInError`
        - `RestAPINotLoggedInError`
    - `RestAPIConnectionError`: transport failure or timeout
        - `RestAPITLSError`: the server's certificate is not trusted, or the TLS settings are unusable
    - `RestAPIOperationError`: structured HTTP error response carrying `.status_code`, `.code`, `.message`, and `.detail`
    - `RestAPIProtocolError`: response failed wire model validation or did not match the server protocol
        - `InvalidServerRestAPILoginResponseError`

Every method in the [`RestAPI` reference](../../reference/api/rest-api-reference.md) states
the permission it requires and the `RestAPIOperationError` status and `code` values
specific to it. Errors every call can return (401 `UNAUTHORIZED_ERROR` for a session that
was logged out, 403 `FORBIDDEN_ERROR` for a missing permission) are described once on the
`RestAPI` class. Branch on `code` rather than on the message, which is meant for people:

```python
from consortium.api.exceptions import RestAPIOperationError

try:
    await rest_api.start_listener(listener_id=listener_id)
except RestAPIOperationError as exc:
    if exc.code != "LISTENER_ALREADY_RUNNING_ERROR":
        raise
```

## Both WebSocket clients

These are about making a connection, or using a client that has none:

- `WebsocketsAPIError`
    - `WebsocketsAPIConnectionError`
        - `WebsocketsAPIFailedToObtainTicketError`: the `RestAPI` could not get a ticket, for example because it is not logged in
        - `WebsocketsAPIForbiddenError`: the user's role lacks the permission to attach to channels
        - `WebsocketsAPITicketRejectedError`: the server rejected the ticket, or the user lacks the permission
        - `WebsocketsAPIFailedToConnectError`: the connection could not be made
        - `WebsocketsAPIAlreadyConnectedError`
        - `WebsocketsAPINotConnectedError`
    - `InvalidServerWebsocketAPIResponseError`: the server sent something that is not valid

What happens to a connection after it was made is reported by each client's own errors.

## Events client

- `WebsocketsEventsAPIError`
    - `WebsocketsEventsReceiverError`: the connection failed after it was made
        - `WebsocketsEventsConnectionLostError`: the connection dropped or the server closed it
        - `WebsocketsEventsAccessRevokedError`: the server closed the connection because the session or its `USE_EVENTS_WEBSOCKET` permission was revoked
    - `WebsocketsEventsErrorResponseError`: the server answered a request with an error; `errors` contains each error's `code`, `message` and `detail`
    - `InvalidEventTypeError`
    - `EventHandlerNotSubscribedError`
    - `EventTypeNotSubscribedError`

## Channel client

- `WebsocketsChannelAPIError`
    - `WebsocketsChannelClosedError`: the connection closed abnormally, or you sent after it closed. `.close_code` says why, including a lost connection (`1006`) and revoked access (`1008`)
    - `WebsocketsChannelInputNotAcceptedError`: the channel takes no input, or it was already ended
