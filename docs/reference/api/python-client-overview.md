# Python Client Overview

`consortium.api` is the Python client for driving a Consortium server from scripts and
tools. For a walkthrough with examples, see the [Python client
guide](../../server-api/python-client.md).

| Page | Contents |
|---|---|
| [REST API](rest-api-reference.md) | `RestAPI`: one method per REST route, each stating the permission it requires and the errors specific to it |
| [Events API](events-api-reference.md) | `WebsocketsEventsAPI`: subscribing handlers to server events over the events websocket |
| [Exceptions](exceptions-reference.md) | Every error the two clients raise, rooted at `ConsortiumAPIError` |
| Models | The Pydantic models the server sends and accepts, and the enums they use |

Both clients have the same lifecycle: `connect()` to start, `disconnect()` to finish, or
`async with` to do both.

## Errors

When the server rejects a request, `RestAPI` raises `RestAPIOperationError`. Branch on its
`code` (for example `LISTENER_ALREADY_RUNNING_ERROR`): it is stable, while the message is
meant for people. Each `RestAPI` method lists the codes specific to it, and the `RestAPI`
class lists the ones every call can return.
