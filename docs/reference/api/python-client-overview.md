# Python Client Overview

`consortium.api` is the Python client for driving a Consortium server from scripts and
tools. For a walkthrough with examples, see the [Python client
guide](../../server-api/python-client/python-client-overview.md).

| Page | Contents |
|---|---|
| [REST API](rest-api-reference.md) | `RestAPI`: one method per REST route, each stating the permission it requires and the errors specific to it |
| [Events WebSocket API](events-api-reference.md) | `WebsocketsEventsAPI` connects to the server and manages event subscriptions |
| [Channels WebSocket API](channels-api-reference.md) | `WebsocketsChannelAPI` attaches to an open channel to send and receive messages |
| [Exceptions](exceptions-reference.md) | Every error the clients raise, rooted at `ConsortiumAPIError` |
| [Models and enums](#models-and-enums) | Pydantic models for requests, responses and events, and the enums they use |

All three clients support `connect()` and `disconnect()`. To use `async with` across them,
pass the connected `RestAPI` instance to the `WebsocketsEventsAPI` and
`WebsocketsChannelAPI` constructors. See
[Connecting over TLS](../../server-api/python-client/python-client-overview.md#connecting-over-tls) for how
certificate settings are shared.

## Models and enums

| Reference | Look here for |
|---|---|
| [Enums](models/enums-reference.md) | Permissions, event types and states |
| [Server and authentication](models/server-and-auth-models-reference.md) | Configuration, releases, accounts, sessions, roles and WebSocket tickets |
| [Listeners and agents](models/listeners-and-agents-models-reference.md) | Templates, generators, listeners and agents |
| [Tasks and events](models/tasks-and-events-models-reference.md) | Tasks, event logs, WebSocket commands and messages |
| [Channels](models/channels-models-reference.md) | Channel specs, a task's channels and open channels |
| [Repository](models/repository-models-reference.md) | Assets, artifacts, payloads and their recorded references |
| [Options and runnables](models/options-and-runnable-models-reference.md) | Option values and lifecycle status |
| [Requests and errors](models/request-and-error-models-reference.md) | Request bodies, validated request data and error responses |

## Errors

When the server rejects a request, `RestAPI` raises `RestAPIOperationError`. Branch on its
`code` (for example `LISTENER_ALREADY_RUNNING_ERROR`): it is stable, while the message is
meant for people. Each `RestAPI` method lists the codes specific to it, and the `RestAPI`
class lists the ones every call can return.
