"""Client for one channel's websocket (`/api/ws/channels/{channel_id}`).

A channel carries binary messages, each delivered whole and in order. Text messages
control the connection and are handled by the client: each side allows the other to send a
number of bytes, its credit, and the client says when its input ends. What a message holds
is described by the channel's `content_type`, which `RestAPI.get_channel`
returns. The client does not check it: choose the methods for text, JSON or bytes to match.
"""

import asyncio
import codecs
import json
import ssl
import urllib.parse
import uuid
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Self

import websockets
from aiohttp import ClientError
from pydantic import JsonValue, ValidationError
from websockets import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.asyncio.client import ClientConnection
from websockets.protocol import State

from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    InvalidServerWebsocketAPIResponseError,
    RestAPIError,
    RestAPIOperationError,
    WebsocketsAPIAlreadyConnectedError,
    WebsocketsAPIFailedToConnectError,
    WebsocketsAPIFailedToObtainTicketError,
    WebsocketsAPIForbiddenError,
    WebsocketsAPINotConnectedError,
    WebsocketsAPITicketRejectedError,
    WebsocketsChannelClosedError,
    WebsocketsChannelInputNotAcceptedError,
)
from consortium.api.models.channel_models import (
    ChannelCreditMessageModel,
    ChannelEndMessageModel,
    ChannelModel,
    channel_message_cost,
)
from consortium.api.models.enums import ChannelInboundState, UserPermissions
from consortium.api.rest import RestAPI

_TICKET_QUERY_PARAMETER = "ticket"
_HANDSHAKE_REJECTION_STATUS_CODES = (401, 403)
_NOT_FOUND_STATUS_CODE = 404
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
    for the next peer. `end()` ends the input and stays attached, to receive the rest of
    the output. When the server ends the output of a `BIDIRECTIONAL` channel it closes the
    connection: attach again to go on sending.

    `async for message in channel` receives every message until the output has ended.
    `text()` and `json()` do the same and decode what they receive.

    `send()` waits while the server has no space for the message. Output is received in
    the background, up to the channel's capacity, and waits there for `receive()`.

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
        self._reset(capacity=0, has_output=False, takes_input=False)

    # The state of one connection.
    def _reset(self, capacity: int, has_output: bool, takes_input: bool) -> None:
        self._capacity = capacity
        self._takes_input = takes_input
        # One message or end of input at a time, in the order they were asked for.
        self._sending = asyncio.Lock()
        self._credit = 0
        # Set when there is more credit, or the connection closed.
        self._credit_changed = asyncio.Event()
        self._received: asyncio.Queue[bytes] = asyncio.Queue()
        # Space for output that the server was not told about yet.
        self._space = capacity if has_output else 0
        self._space_worth_granting = asyncio.Event()
        if has_output:
            self._space_worth_granting.set()
        # Why nothing more is received, once `_received` is shut down.
        self._ended_by: Exception | None = None
        self._reader: asyncio.Task[None] | None = None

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
            WebsocketsAPIForbiddenError: If the user's role lacks
                `USE_CHANNELS_WEBSOCKET`.
            WebsocketsAPITicketRejectedError: If the server rejected the handshake: the
                ticket expired or was spent, or the role has just lost the permission.
            WebsocketsAPIFailedToConnectError: If the channel's metadata could not be
                read, or the connection could not be made, or not within 10 seconds.
                This includes a certificate that is not trusted and a `tls_ca_file` that
                cannot be loaded.
        """
        if self.connected:
            raise WebsocketsAPIAlreadyConnectedError
        # Copied from the events client: a refused handshake arrives as an HTTP status.
        try:
            ticket_response = await self._rest_api.issue_websocket_ticket()
        except (RestAPIError, ClientError) as exc:
            if isinstance(exc, RestAPIOperationError) and exc.status_code == 403:
                raise WebsocketsAPIForbiddenError(
                    permission=UserPermissions.USE_CHANNELS_WEBSOCKET
                ) from exc
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=str(exc),
            ) from exc
        channel = await self._fetch_channel()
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
        self._reset(
            capacity=0 if channel is None else channel.capacity,
            has_output=channel is not None and channel.direction.has_outbound,
            takes_input=channel is None
            or channel.inbound_state is ChannelInboundState.OPEN,
        )
        self._reader = asyncio.create_task(self._read(websocket=self._websocket))

    # The channel's metadata, or None if it is not open. The server then closes the
    # websocket right away, and its close code says why.
    async def _fetch_channel(self) -> ChannelModel | None:
        try:
            return await self._rest_api.get_channel(channel_id=self.channel_id)
        except RestAPIOperationError as exc:
            if exc.status_code == _NOT_FOUND_STATUS_CODE:
                return None
            if exc.status_code == 403:
                raise WebsocketsAPIForbiddenError(
                    permission=UserPermissions.USE_CHANNELS_WEBSOCKET
                ) from exc
            if exc.status_code in _HANDSHAKE_REJECTION_STATUS_CODES:
                raise WebsocketsAPITicketRejectedError from exc
            raise WebsocketsAPIFailedToConnectError from exc
        except (RestAPIError, ClientError) as exc:
            raise WebsocketsAPIFailedToConnectError from exc

    # Always reading, whatever `receive()` and `send()` wait for: credit, pings and the
    # server closing the connection all arrive behind its output.
    async def _read(self, websocket: ClientConnection) -> None:
        granting = asyncio.create_task(self._grant_credit(websocket=websocket))
        try:
            while True:
                message = await websocket.recv()
                if isinstance(message, bytes):
                    self._received.put_nowait(message)
                    continue
                credit = ChannelCreditMessageModel.model_validate_json(message)
                self._credit += credit.bytes
                self._credit_changed.set()
        except ConnectionClosed as exc:
            self._ended_by = exc
        except ValidationError as exc:
            self._ended_by = exc
            await websocket.close(code=_GOING_AWAY)
        finally:
            granting.cancel()
            self._received.shutdown()
            self._credit_changed.set()

    # Allows the server to send as much again as was received. A task of its own, so that
    # cancelling `receive()` loses neither a message nor credit.
    async def _grant_credit(self, websocket: ClientConnection) -> None:
        try:
            while True:
                await self._space_worth_granting.wait()
                self._space_worth_granting.clear()
                credit = ChannelCreditMessageModel(bytes=self._space)
                self._space = 0
                await websocket.send(credit.model_dump_json())
        except ConnectionClosed:
            pass

    async def receive(self) -> bytes | None:
        """Receive the next message the server sent.

        Returns:
            The message, or None once the connection ended normally: the server
            closed it because everything was received or nothing is left to do, or this
            client called `disconnect()`.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelClosedError: If the connection closed with any other code.
            InvalidServerWebsocketAPIResponseError: If the server sent a text message
                that is not a valid control message.
        """
        self._require_websocket()
        try:
            message = await self._received.get()
        except asyncio.QueueShutDown:
            exc = self._ended_by
            if not isinstance(exc, ConnectionClosed):
                raise InvalidServerWebsocketAPIResponseError from exc
            if self._ended_normally(exc=exc):
                return None
            raise WebsocketsChannelClosedError(
                channel_id=self.channel_id,
                close_code=self._received_close_code(exc=exc),
            ) from exc
        self._space += channel_message_cost(message)
        # Not for every small message. But always once nothing is left to receive: the
        # server may have a message larger than the credit it has left.
        if self._space >= self._capacity // 4 or self._received.empty():
            self._space_worth_granting.set()
        return message

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Receive each message the server sends, until `receive()` returns None.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelClosedError: If the connection closed with any other code
                than a normal end, after the messages received before it.
            InvalidServerWebsocketAPIResponseError: If the server sent a text message
                that is not a valid control message.
        """
        while (message := await self.receive()) is not None:
            yield message

    async def text(self) -> AsyncIterator[str]:
        """Receive the output of a `TEXT` or `TERMINAL` channel as text, until it ends.

        The text comes in pieces to join: one may end anywhere, such as in the middle of a
        line. A character split across two messages is put back together, so receive the
        whole output with one call. Bytes that are not UTF-8 are replaced with U+FFFD.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelClosedError: If the connection closed with any other code
                than a normal end, after the text received before it.
            InvalidServerWebsocketAPIResponseError: If the server sent a text message
                that is not a valid control message.
        """
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        async for message in self:
            if text := decoder.decode(message):
                yield text
        if text := decoder.decode(b"", final=True):
            yield text

    async def json(self) -> AsyncIterator[JsonValue]:
        """Receive each message of a `JSON` channel as the value it holds, until the
        output ends.

        Raises:
            ValueError: If a message is not valid JSON. Call `json()` again to go on with
                the message after it.
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelClosedError: If the connection closed with any other code
                than a normal end, after the messages received before it.
            InvalidServerWebsocketAPIResponseError: If the server sent a text message
                that is not a valid control message.
        """
        async for message in self:
            yield json.loads(message)

    async def send(self, message: bytes) -> None:
        """Send one message to the server.

        Waits while the server has no space for it. Messages are sent in the order of the
        calls.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelInputNotAcceptedError: If the channel takes no input.
            WebsocketsChannelClosedError: If the connection is closed, including while
                waiting.
        """
        websocket = self._require_websocket()
        async with self._sending:
            self._require_input(websocket=websocket)
            cost = channel_message_cost(message)
            # A message that can never fit is not held back: the server refuses it and
            # says why.
            while (
                self._credit < min(cost, self._capacity)
                and websocket.state is State.OPEN
            ):
                self._credit_changed.clear()
                await self._credit_changed.wait()
            # First, as a cancelled send has still written the message.
            self._credit -= cost
            await self._send(websocket=websocket, message=message)

    async def send_text(self, text: str) -> None:
        """Send text as one UTF-8 message, for a `TEXT` or `TERMINAL` channel.

        Nothing is added to it: end a line with a newline yourself.

        Raises:
            UnicodeEncodeError: If the text holds a surrogate, which UTF-8 cannot encode.
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelInputNotAcceptedError: If the channel takes no input.
            WebsocketsChannelClosedError: If the connection is closed, including while
                waiting.
        """
        await self.send(message=text.encode())

    async def send_json(self, value: JsonValue) -> None:
        """Send a value as one message, for a `JSON` channel.

        Raises:
            TypeError: If the value holds something JSON has no type for.
            ValueError: If the value holds NaN or an infinity, or itself.
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelInputNotAcceptedError: If the channel takes no input.
            WebsocketsChannelClosedError: If the connection is closed, including while
                waiting.
        """
        await self.send(message=json.dumps(value, allow_nan=False).encode())

    async def end(self) -> None:
        """End the input. The server still receives everything sent before.

        Stays attached: `receive()` returns the rest of the output, and None once the
        server has ended it as well.

        Raises:
            WebsocketsAPINotConnectedError: If `connect()` was never called.
            WebsocketsChannelInputNotAcceptedError: If the channel takes no input.
            WebsocketsChannelClosedError: If the connection is closed.
        """
        websocket = self._require_websocket()
        async with self._sending:
            self._require_input(websocket=websocket)
            await self._send(
                websocket=websocket, message=ChannelEndMessageModel().model_dump_json()
            )
            self._takes_input = False

    async def disconnect(self) -> None:
        """Detach from the channel, leaving it open for the next peer.

        A no-op when not connected.
        """
        if self._websocket is None or self._reader is None:
            return
        await complete_cleanup(
            self._close(websocket=self._websocket, reader=self._reader)
        )

    @staticmethod
    async def _close(websocket: ClientConnection, reader: asyncio.Task[None]) -> None:
        if websocket.state is State.OPEN:
            await websocket.close(code=_GOING_AWAY)
        await reader

    async def _send(self, websocket: ClientConnection, message: bytes | str) -> None:
        try:
            await websocket.send(message)
        except ConnectionClosed as exc:
            raise WebsocketsChannelClosedError(
                channel_id=self.channel_id,
                close_code=self._received_close_code(exc=exc),
            ) from exc

    # A closed connection is reported as that by the send that follows.
    def _require_input(self, websocket: ClientConnection) -> None:
        if not self._takes_input and websocket.state is State.OPEN:
            raise WebsocketsChannelInputNotAcceptedError(channel_id=self.channel_id)

    def _require_websocket(self) -> ClientConnection:
        if self._websocket is None:
            raise WebsocketsAPINotConnectedError
        return self._websocket

    # The server ending its direction with 1000 is a normal end, and so is a close this
    # client started with `disconnect()`: the server echoing its code, or dropping the
    # connection after it. The websockets library sends a close of its own, with another
    # code, when it gives a connection up.
    # A different code from the server is its own close, raced with this client's, and is
    # reported (a message too large for the channel just before it, for example).
    @staticmethod
    def _ended_normally(exc: ConnectionClosed) -> bool:
        if exc.rcvd is None:
            return exc.sent is not None and exc.sent.code == _GOING_AWAY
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
