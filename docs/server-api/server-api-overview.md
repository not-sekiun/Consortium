# Server API Overview

The server exposes its functionality to clients through two complementary interfaces: a
request/response REST API and a push-based Events WebSocket API. Together they let you
drive the framework and react to what happens inside it.

## REST API

The [REST API](rest-api/introduction.md) is the primary way to interact with the server.
It is a thin request/response layer over the framework's services, covering operations
such as authenticating, managing listeners and agents, building payloads, and working
with assets and artifacts. It is automatically documented via OpenAPI (Swagger UI and
ReDoc), and most endpoints require a Bearer token obtained from `/api/login`.

See the [REST API introduction](rest-api/introduction.md) for the base URL, interactive
documentation, and authentication.

## Events WebSocket API

The [Events WebSocket API](events-websockets-api/introduction.md) provides real-time,
server-push notifications. Instead of polling the REST API, you open a WebSocket to
`/api/ws/events`, subscribe to the events you care about, and receive their payloads as
JSON the moment they fire. This suits both clients reacting to server activity and
standalone scripts for automation.

See the [Events WebSocket API introduction](events-websockets-api/introduction.md) to
get started with subscriptions and action commands.

## Show text safely

Both APIs return text exactly as it was stored. Names, descriptions, task output and error
messages can come from an agent or another operator, and can hold characters that act on
whatever shows them: a terminal can be made to clear the screen or change the clipboard,
and a new line in a name can look like a message of your own program.

The server does not remove these characters, so that you get what was really sent. Whoever
shows the text escapes it, at the point where it is shown:

- **In a terminal or a log**, use
  [`escape_text` and `escape_message`](../reference/api/terminal-text-reference.md) from
  the Python client. The Consortium client, CLI, harness and server log use them too. In
  another language, do what they describe.
- **On a web page**, escape HTML, for example by setting text and not markup.

The server does refuse text that UTF-8 cannot encode.

## Python Client (`consortium.api`)

If you are writing automation, tooling, or custom clients in Python, the
[`consortium.api`](python-client.md) package wraps both the REST API (`RestAPI`) and the
Events WebSocket API (`WebsocketsEventsAPI`) with typed Pydantic wire models and
automatic single-use ticket handling. It is the same transport layer used internally by
the Consortium client and agentic harness.
