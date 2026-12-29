The Events WebSocket API uses the same login session as the REST API. The browser `WebSocket`
constructor has no option for custom request headers, so Consortium uses a single-use
ticket for the handshake across all clients.

The examples assume the default HTTP configuration. For a server using
[TLS](../../server-usage/server-configuration.md#https), use `https://` for REST
requests and `wss://` for the WebSocket connection.

## Connection sequence

1. `POST /api/login` with your credentials to receive a JSON Web Token (JWT).
2. `POST /api/ws/tickets` with that token in the `Authorization` header to receive a
   short-lived, single-use **ticket**.
3. Open the WebSocket with the ticket in the query string:
   `ws://localhost:9999/api/ws/events?ticket=TICKET`.

The ticket is the handshake's only credential. An `Authorization` header sent on a
handshake is ignored entirely, and a handshake without a ticket is rejected.

The login endpoint accepts `username` and `password` as form fields and returns
an [OAuth 2.0](https://oauth.net/2/) response.

```json title="OAuth 2.0 response"
{
  "access_token": "JWT",
  "token_type": "bearer"
}
```

`JWT` stands for the token string in this example.

## Authenticating with the REST API

In the example below, we use the `requests` library to authenticate with the REST API
and receive a JSON Web Token.

```py title="print_jwt.py"
import requests  # (1)!

USERNAME = "admin"  # (2)!
PASSWORD = "admin"
AUTHORIZATION_URL = "http://localhost:9999/api/login"


def get_jwt(username: str, password: str, authorization_url: str) -> str:
    response = requests.post(
        authorization_url, data={"username": username, "password": password}
    )
    return response.json()["access_token"]


def main() -> None:
    jwt = get_jwt(
        username=USERNAME, password=PASSWORD, authorization_url=AUTHORIZATION_URL
    )
    print(jwt)


if __name__ == "__main__":
    main()
```

1. `requests` is a third party library, install it from
   [PyPI](https://pypi.org/project/requests/) with your preferred package manager of
   choice.
2. By default, the server binds at `0.0.0.0:9999`. Set these constants to an account
   that exists on your server (see
   [Creating the first account](../../server-usage/user-accounts.md#creating-the-first-account)).

If all goes well you should see the JSON Web Token printed to the console. It should
look like a long string of random alphanumeric characters with 3 distinct segments
separated with dots. Here's mine (don't bother, its already invalid now):

```plaintext title="What you should see in your terminal"
eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiI5MGNkMmE1YS1jMGYyLTQ5OGUtYjljZC1hY2M5NzgxOGE5OWMiLCJpYXQiOjE3MjM0MjIyMjMsImV4cCI6MTcyMzUwODYyM30.fHSHPilgfR29D2Rpoyv6zX-FMqP88eJy-W1noIj0OCI
```

!!! warning
    The JSON Web Token is what controls your access to the events API. Even if someone
    were not to know your username and password, they could still access the events API
    (and **every other** API endpoint that you have the relevant permissions for) if
    they had your JWT. **Keep it secure**.

## Obtaining a WebSocket ticket

A ticket is exchanged for over ordinary HTTP, where the JSON Web Token travels in the
`Authorization` header as usual. Send a `POST` request to `/api/ws/tickets`. The endpoint
takes **no request body and no user identifier**: a ticket is always minted for the
calling token's own session, so there is no shape of request that asks for somebody
else's.

```json title="Response from /api/ws/tickets"
{
  "ticket": "TICKET",
  "time_to_live_seconds": 30
}
```

| Field                  | Description                                                     |
|------------------------|-----------------------------------------------------------------|
| `ticket`               | The opaque ticket string to present on the handshake.           |
| `time_to_live_seconds` | How long the ticket stays redeemable for, in seconds.           |

The ticket is opaque: it encodes nothing about your token or your account, and neither
can be derived from it. Three properties govern how you use one:

- **Single use.** A ticket authenticates exactly one handshake and is spent the moment
  the server redeems it. Every connection needs its own ticket, including a reconnect
  after a dropped connection and each of several connections opened at once.
- **Short-lived.** The ticket expires shortly after issue. Read the window from
  `time_to_live_seconds` rather than hardcoding it, and obtain the ticket immediately
  before connecting rather than holding one for later.
- **Bound to your session.** The ticket names the session that asked for it, so the
  connection it opens is that session's. Logging out invalidates any ticket issued to
  that session, whether or not it has expired.

!!! note
    Issuing a ticket requires the `USE_EVENTS_WEBSOCKET` or the `USE_CHANNELS_WEBSOCKET`
    permission, and each WebSocket endpoint checks its own permission again at the
    handshake. Obtaining a ticket is therefore never a way around that check. See
    [Roles and Permissions](../../server-usage/roles-and-permissions.md).

Two failures are worth handling on this endpoint:

| Status | Meaning                                                                          |
|--------|----------------------------------------------------------------------------------|
| `429`  | The endpoint's rate limit has been tripped. Back off and retry.                  |
| `503`  | The server is holding too many outstanding tickets and cannot issue more right now. Retry in a moment. |

The endpoint is [rate limited](../rest-api/limits.md#rate-limits) to 20 requests per minute
per client address. A client
needs exactly one ticket per handshake, so only page reloads and reconnect attempts
spend from that budget and normal use never approaches it. A reconnect loop that retries
without backing off will.

!!! warning
    A ticket is a credential, and unlike the JSON Web Token it travels in a **URL**.
    URLs are logged in far more places than headers are (proxies, access logs, browser
    history), so treat a ticket as sensitive: never log it, never persist it, and never
    reuse one. Its short life is what bounds the damage of a leaked ticket, which is
    why the window is deliberately tight.

## Connecting to the WebSocket endpoint

With a ticket in hand you can connect to the WebSocket endpoint at
`ws://localhost:9999/api/ws/events`, passing the ticket as the `ticket` query parameter.

```py title="connect_to_ws.py"
import asyncio
import websockets

TICKET = "YOUR_TICKET"  # (1)!
EVENTS_API_URL = "ws://localhost:9999/api/ws/events"


async def main():
    async with websockets.connect(f"{EVENTS_API_URL}?ticket={TICKET}") as websocket:
        pass


if __name__ == "__main__":
    asyncio.run(main())
```

1. Replace `YOUR_TICKET` with a ticket obtained from `/api/ws/tickets`. Tickets expire
   within seconds, so in practice you obtain one in the same script that connects
   rather than pasting one in. See [putting it all together](#putting-it-all-together)
   below.

This example opens the WebSocket and closes it without subscribing to events.
It prints nothing on success. If the server refuses the handshake, the
`websockets` library raises an exception.

```plaintext title="Failed connection attempt"
websockets.exceptions.InvalidStatus: server rejected WebSocket connection: HTTP 403
```

The server deliberately gives no reason for a refusal. A ticket that was never issued,
one that has expired, and one that has already been redeemed are all rejected
identically, so that the handshake cannot be used to probe which of the three is the
case. If this happens, the likely causes in order are: the ticket was already spent on
an earlier connection, too long passed between obtaining it and connecting, the session
the ticket was issued for has since logged out, or the URL is wrong. If you want more
information about what _exactly_ failed you have to start the server in debug mode by
running the server with the `-d` or `--debug` flag.

```shell title="Start the server in debug mode"
uv run consortium.py server -d
```

## Session and permission revocation

An accepted connection remains usable only while its session is active and its role
grants `USE_EVENTS_WEBSOCKET`. The server checks both immediately after accepting the
connection, whenever it receives a client message, and before sending each event or
action response.

Logging out revokes that session, and so does its access token expiring, by
default 24 hours after login (see
[Session lifetime](../../server-usage/server-configuration.md#session-lifetime)). Deleting an account or changing its role revokes all of that account's sessions,
including role promotions. Removing `USE_EVENTS_WEBSOCKET`
from a role, or deleting the role, also prevents existing connections using that role
from continuing.

When a check fails, the server removes the connection's subscriptions and closes it
with code `1008` (policy violation), without processing the received action or sending
the queued frame. An idle connection can remain open until the next incoming message
or queued outgoing frame triggers a check. A connection subscribed to `USER_UPDATED`
closes as soon as its role loses `USE_EVENTS_WEBSOCKET`.

Most events also require
[permission to read their object](../../server-usage/roles-and-permissions.md#events-websocket-api).
The server checks it when you subscribe and again before sending each event. If a role
loses it, connections using that role stay open and keep their subscriptions, but no
longer receive those events.

To learn of such changes, subscribe to `USER_UPDATED`. The server sends it to a session
when its display name, username, role or permissions change, whatever permissions it has.
Its data holds only the session's `user_id`.

To reconnect, the account must have the required permission. Log in again if the session
was revoked, obtain a fresh ticket, and recreate the subscriptions. See
[User Accounts](../../server-usage/user-accounts.md#session-revocation) for which account
updates revoke sessions.

## Putting it all together

All together, the script to receive a JSON Web Token, exchange it for a ticket, and then
make a WebSocket connection to the events API looks like this:

```py title="event_notifier.py"
import asyncio
import requests
import websockets

USERNAME = "admin"
PASSWORD = "admin"
AUTHORIZATION_URL = "http://localhost:9999/api/login"
TICKET_URL = "http://localhost:9999/api/ws/tickets"
EVENTS_API_URL = "ws://localhost:9999/api/ws/events"


def get_jwt(username: str, password: str, authorization_url: str) -> str:
    response = requests.post(
        authorization_url,
        data={"username": username, "password": password},
    )
    return response.json()["access_token"]


def get_ticket(jwt: str, ticket_url: str) -> str:  # (1)!
    response = requests.post(ticket_url, headers={"Authorization": f"Bearer {jwt}"})
    response.raise_for_status()
    return response.json()["ticket"]


async def main():
    jwt = get_jwt(
        username=USERNAME,
        password=PASSWORD,
        authorization_url=AUTHORIZATION_URL,
    )
    ticket = get_ticket(jwt=jwt, ticket_url=TICKET_URL)

    async with websockets.connect(f"{EVENTS_API_URL}?ticket={ticket}") as websocket:
        pass


if __name__ == "__main__":
    asyncio.run(main())
```

1. Call this once per connection, immediately before connecting. Holding the returned
   ticket, or reusing it for a second connection, gets that connection rejected.

We will be building off of this script to make a basic event notification system.
