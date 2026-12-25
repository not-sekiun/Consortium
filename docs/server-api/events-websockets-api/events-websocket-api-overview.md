# Events WebSocket API Overview

The Events WebSocket API lets you subscribe to framework events and receive real-time
notifications at `/api/ws/events`. The server's OpenAPI schema covers the REST API.
For the WebSocket protocol, see [Authentication](authentication.md),
[Sending Action Commands](sending-action-commands.md) and
[Server Messages](server-messages.md).

## Overview

1. `POST /api/login` with credentials to receive a [JSON Web Token](https://jwt.io/).
2. `POST /api/ws/ticket` with that token in the `Authorization` header to receive a
   short-lived, single-use ticket. The server authenticates the WebSocket handshake
   using this ticket.
3. Open a WebSocket to `/api/ws/events?ticket=TICKET`.
4. Send action commands as JSON strings to subscribe, unsubscribe, or query
   subscriptions.
5. Receive event payloads as JSON whenever a subscribed event fires.

Each connection needs its own freshly issued ticket. See
[authentication](authentication.md) for the full exchange.

## Usage

The events API suits two use cases: embedding in a client to react to server-push events
without polling, or running standalone for scripting and automation. This documentation
focuses on the standalone case, building a simple notification system from the ground
up.

!!! tip "Calling the Events WebSocket API from Python"
    If you want a ready-made typed async client with automatic ticket minting and
    `EventMessageModel` validation, see
    [`consortium.api.events.WebsocketsEventsAPI`](../python-client.md#using-websocketseventsapi).
