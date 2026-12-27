"""Client for one channel's websocket (`/api/ws/channels/{channel_id}`).

A channel carries binary messages, each delivered whole and in order. The client never
decodes them: what a message holds is described by the channel's `content_type`, which
`RestAPI.get_channel_by_channel_id` returns.
"""

import ssl
import urllib.parse
import uuid
from types import TracebackType
from typing import Self

import websockets
from aiohttp import ClientError
from websockets import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.asyncio.client import ClientConnection
from websockets.protocol import State

from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    InvalidServerWebsocketAPIResponseError,
    RestAPIError,
    WebsocketsAPIAlreadyConnectedError,
    WebsocketsAPIFailedToConnectError,
    WebsocketsAPIFailedToObtainTicketError,
    WebsocketsAPINotConnectedError,
    WebsocketsAPITicketRejectedError,
    WebsocketsChannelClosedError,
)
from consortium.api.rest import RestAPI

_TICKET_QUERY_PARAMETER = "ticket"
_HANDSHAKE_REJECTION_STATUS_CODES = (401, 403)
_NORMAL_CLOSURE = 1000
_GOING_AWAY = 1001
# What websockets reports for a connection that ended without a close frame.
_ABNORMAL_CLOSURE = 1006


class WebsocketsChannelAPI:
    """Client for one channel's websocket.

    Construct it with a logged in `RestAPI` and the ID of an open channel. Used as an
    async context manager it connects on entry and disconnects on exit. Each connection
    authenticates with a single-use ticket minted from the `RestAPI`, so the user must
    hold the `USE_CHANNELS_WEBSOCKET` permission.

    A channel has at most one peer. `disconnect()` detaches and leaves everything open
    for the next peer; `end()` also ends the direction this client sends on. A websocket
    cannot half-close, so on a `BIDIRECTIONAL` channel the connection ends when either
    side ends its direction: attach again to continue the other.

    A message the server sent just before the connection dropped may be lost in flight.

    Args:
        rest_api: Source of the connection's ticket, and of the server's host, port and
            TLS settings.
        channel_id: The ID of the channel to attach to.

    Attributes:
        channel_id: The ID of the channel.
    """

    def __init__(self, rest_api: RestAPI, channel_id: str | uuid.UUID):
        self.channel_id = str(channel_id)
        self._rest_api = rest_api
        self._websocket: ClientConnection | None = None

    def __str__(self):
        return f"Client Websockets Channel API ({self.channel_id})"

    @property
    def connected(self) -> bool:
        """Whether the connection is open."""
        return self._websocket is not None and self._websocket.state is State.OPEN

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.disconnect()

    async def connect(self) -> None:
        """Attach to the channel.

        Raises:
            WebsocketsAPIAlreadyConnectedError: If already connected.
            WebsocketsAPIFailedToObtainTicketError: If the ticket could not be
                obtained, for example because the `RestAPI` is not logged in.
            WebsocketsAPITicketRejectedError: If the server rejected the handshake: the
                ticket expired or was spent, or the user lacks the permission.
            WebsocketsAPIFailedToConnectError: If the connection could not be made, or
                not within 10 seconds. This includes a certificate that is not trusted
                and a `tls_ca_file` that cannot be loaded.
        """
        if self.connected:
            raise WebsocketsAPIAlreadyConnectedError
        # Copied from the events client: a refused handshake arrives as an HTTP status.
        try:
            ticket_response = await self._rest_api.issue_websocket_ticket()
        except (RestAPIError, ClientError) as exc:
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=str(exc),
            ) from exc
        query_string = urllib.parse.urlencode(
            {_TICKET_QUERY_PARAMETER: ticket_response.ticket}
        )
        scheme = "wss" if self._rest_api.use_tls else "ws"
        url = (
            f"{scheme}://{self._rest_api.remote_host}:{self._rest_api.remote_port}"
            f"/api/ws/channels/{urllib.parse.quote(self.channel_id)}?{query_string}"
        )
        try:
            # The server enforces each channel's capacity, so the client sets no
            # message size limit of its own.
            self._websocket = await websockets.connect(
                url,
                ssl=(
                    ssl.create_default_context(cafile=self._rest_api.tls_ca_file)
                    if self._rest_api.use_tls
                    else None
                ),
                open_timeout=10,
                max_size=None,
                # REST requests do not use the system's proxy either.
                proxy=None,
            )
        except InvalidStatus as exc:
            if exc.response.status_code in _HANDSHAKE_REJECTION_STATUS_CODES:
                raise WebsocketsAPITicketRejectedError from exc
            raise WebsocketsAPIFailedToConnectError from exc
        except (InvalidHandshake, ConnectionClosed, OSError, TimeoutError) as exc:
            raise WebsocketsAPIFailedToConnectError from exc

    async def receive(self) -> bytes | None:
        """Receive the next message the server sent.

        Returns:
            The message, or None once the connection ended normally: the server
            closed it with `1000` because its direction is drained or nothing is left
            to do, or this client called `end()` or `disconnect()`.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelClosedError: If the connection closed with any other code.
            InvalidServerWebsocketAPIResponseError: If the server sent a text message.
        """
        websocket = self._require_websocket()
        try:
            message = await websocket.recv()
        except ConnectionClosed as exc:
            if self._ended_normally(exc=exc):
                return None
            raise WebsocketsChannelClosedError(
                channel_id=self.channel_id,
                close_code=self._received_close_code(exc=exc),
            ) from exc
        if isinstance(message, str):
            raise InvalidServerWebsocketAPIResponseError
        return message

    async def send(self, message: bytes) -> None:
        """Send one message to the server.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelClosedError: If the connection is closed.
        """
        websocket = self._require_websocket()
        try:
            await websocket.send(message)
        except ConnectionClosed as exc:
            raise WebsocketsChannelClosedError(
                channel_id=self.channel_id,
                close_code=self._received_close_code(exc=exc),
            ) from exc

    async def end(self) -> None:
        """End the direction this client sends on, and close the connection.

        On an `OUTPUT` channel this only detaches. A no-op when not connected.
        """
        await self._close(code=_NORMAL_CLOSURE)

    async def disconnect(self) -> None:
        """Detach from the channel, leaving it open for the next peer.

        A no-op when not connected.
        """
        await self._close(code=_GOING_AWAY)

    async def _close(self, code: int) -> None:
        websocket = self._websocket
        if websocket is None or websocket.state is not State.OPEN:
            return
        await complete_cleanup(websocket.close(code=code))

    def _require_websocket(self) -> ClientConnection:
        if self._websocket is None:
            raise WebsocketsAPINotConnectedError
        return self._websocket

    # The server ending its direction with 1000 is a normal end, and so is a close this
    # client started with `end()` or `disconnect()`: the server echoing its code, or
    # dropping the connection after it. The websockets library sends a close of its own,
    # with another code, when it gives a connection up.
    # A different code from the server is its own close, raced with this client's, and is
    # reported (a message too large for the channel just before `end()`, for example).
    @staticmethod
    def _ended_normally(exc: ConnectionClosed) -> bool:
        if exc.rcvd is None:
            return exc.sent is not None and exc.sent.code in (
                _NORMAL_CLOSURE,
                _GOING_AWAY,
            )
        if exc.rcvd.code == _NORMAL_CLOSURE:
            return True
        return (
            exc.sent is not None
            and not exc.rcvd_then_sent
            and exc.rcvd.code == exc.sent.code
        )

    @staticmethod
    def _received_close_code(exc: ConnectionClosed) -> int:
        return _ABNORMAL_CLOSURE if exc.rcvd is None else exc.rcvd.code
