# Server API Overview

The server exposes its functionality to clients through complementary interfaces: a
request/response REST API, a push-based Events WebSocket API, and a Channels WebSocket API
for streaming task I/O. Together they let you drive the framework and react to what
happens inside it.

Another interface, the Remote Providers gRPC API, allows external programs to register
remote agent generators and remote listeners with the server.

## REST API

The [REST API](rest-api/rest-api-overview.md) is the primary way to interact with the server.
It is a thin request/response layer over the framework's services, covering operations
such as authenticating, managing listeners and agents, building payloads, and working
with assets and artifacts. It is automatically documented via OpenAPI (Swagger UI and
ReDoc), and most endpoints require a Bearer token obtained from `/api/login`.

See the [REST API overview](rest-api/rest-api-overview.md) for the base URL, interactive
documentation, and authentication.

## Events WebSocket API

The [Events WebSocket API](events-websockets-api/events-websocket-api-overview.md) provides real-time,
server-push notifications. Instead of polling the REST API, you open a WebSocket to
`/api/ws/events`, subscribe to the events you care about, and receive their payloads as
JSON the moment they fire. This suits both clients reacting to server activity and
standalone scripts for automation.

See the [Events WebSocket API overview](events-websockets-api/events-websocket-api-overview.md) to
get started with subscriptions and action commands.

## Channels WebSocket API

The [Channels WebSocket API](channels-websocket-api/channels-websocket-api-overview.md)
attaches a client to an open channel (such as a running task's output or input stream)
over a WebSocket at `/api/ws/channels/{channel_id}`. For custom client implementations,
see [Writing a Channel Client](channels-websocket-api/writing-a-channel-client.md).

## Remote Providers gRPC API

The [Remote Providers gRPC API](remote-providers-api/remote-providers-grpc-api-overview.md) allows external
programs in any language with gRPC support to register agent templates and listener
templates, build agent payloads, and run listeners outside the server process. It is
disabled by default.

## Text is returned unescaped

The REST and Events WebSocket APIs return text exactly as it was stored. Names,
descriptions, task output and error messages can come from an agent or another operator,
and can hold characters that act on whatever shows them: a terminal can be made to clear
the screen or change the clipboard, a new line in a name can look like a message of your
own program, and a web page can run markup.

The server does not remove or escape any of this, so that you get what was really sent. How
to handle it, and which characters to allow, is up to your program: it can be as strict as
you need. The server does refuse text that UTF-8 cannot encode.

## Python Client (`consortium.api`)

If you are writing automation, tooling, or custom clients in Python, the
[`consortium.api`](python-client/python-client-overview.md) package wraps the REST API (`RestAPI`), the Events
WebSocket API (`WebsocketsEventsAPI`), and the Channels WebSocket API
(`WebsocketsChannelAPI`) with typed Pydantic wire models and automatic single-use ticket
handling. It is the same transport layer used internally by the Consortium client and
agentic harness.
