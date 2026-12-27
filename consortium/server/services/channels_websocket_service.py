import asyncio
from typing import TYPE_CHECKING, Any, cast

from fastapi import WebSocket, WebSocketDisconnect, status
from loguru import logger

from consortium.api.models.enums import (
    ChannelInboundState,
    ChannelOutboundState,
    UserPermissions,
)
from consortium.framework.channels import END_OF_STREAM, ChannelPeer
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelClosedError,
    ChannelReceiverGoneError,
)
from consortium.server.exceptions.service_exceptions.channels_service_exceptions import (
    ChannelAlreadyAttachedError,
    ChannelNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.user_objects import User
from consortium.server.services.channels_service import ChannelsService
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)

if TYPE_CHECKING:
    from consortium.server.services.authorization_service import AuthorizationService
    from consortium.server.services.users_service import UsersService

# Application close codes follow the 4000 + HTTP status convention.
CHANNEL_NOT_FOUND_CLOSE_CODE = 4404
CHANNEL_ALREADY_ATTACHED_CLOSE_CODE = 4409
CHANNEL_GONE_CLOSE_CODE = 4410


# Raised by a connection task to end the connection with a close code. The connection
# task alone closes the socket, once every task of the connection has stopped.
class _CloseConnection(Exception):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class _ClientDisconnected(Exception):
    pass


# One instance per accepted websocket connection.
class _ChannelsWebsocketHandler:
    def __init__(
        self,
        websocket: WebSocket,
        user: User,
        channel_id: str,
        channels_service: ChannelsService,
        users_service: UsersService,
        authorization_service: AuthorizationService,
        service_logger: Any,
    ):
        self._websocket = websocket
        self._user = user
        self._channel_id = channel_id
        self._channels_service = channels_service
        self._users_service = users_service
        self._authorization_service = authorization_service
        self._logger = service_logger

    def _is_authorized(self) -> bool:
        return self._users_service.has_active_session(
            user_id=self._user.user_id,
        ) and self._authorization_service.has_permission(
            role_id=self._user.role.role_id,
            permission=UserPermissions.USE_CHANNELS_WEBSOCKET,
        )

    async def _close(self, code: int) -> None:
        try:
            await self._websocket.close(code=code)
        except Exception as exc:
            self._logger.warning(
                "Failed to close the channel WebSocket connection for {} with code {}: "
                "{}: {}",
                self._user,
                code,
                type(exc).__name__,
                exc,
            )

    async def _read_loop(self, peer: ChannelPeer) -> None:
        # Always running, so a disconnect is seen even on an OUTPUT-only channel. A
        # message waiting for buffer space stops this loop, which is what carries back
        # pressure to the client through TCP.
        channel = peer.channel
        direction = channel.spec.direction
        while True:
            message = await self._websocket.receive()
            if message["type"] == "websocket.disconnect":
                # A normal close from the client ends the client's direction; any other
                # disconnect only detaches. On an OUTPUT-only channel the client is not
                # a sender, so it has nothing to end, and a connection that is no
                # longer authorized may only detach.
                if (
                    message.get("code", 1000) == 1000
                    and direction.has_inbound
                    and self._is_authorized()
                ):
                    await peer.close_inbound()
                raise _ClientDisconnected

            data = message.get("bytes")
            if data is None or not direction.has_inbound:
                raise _CloseConnection(code=status.WS_1003_UNSUPPORTED_DATA)
            # Every message costs at least one byte, so only a longer one cannot fit.
            if len(data) > channel.spec.capacity:
                raise _CloseConnection(code=status.WS_1009_MESSAGE_TOO_BIG)
            if channel.inbound_state is ChannelInboundState.RECEIVER_GONE:
                raise _CloseConnection(code=CHANNEL_GONE_CLOSE_CODE)
            # Authorization is checked once the message fits, right before it is
            # delivered, so a revocation while it waits for space withholds it. This
            # loop is the peer's only sender, so the send that follows does not wait.
            await peer.wait_sendable(message=data)
            if not self._is_authorized():
                raise _CloseConnection(code=status.WS_1008_POLICY_VIOLATION)
            try:
                await peer.send(message=data)
            # The receiver can go, or a previous peer can have closed the direction,
            # while the message waits for space.
            except ChannelReceiverGoneError, ChannelClosedError:
                raise _CloseConnection(code=CHANNEL_GONE_CLOSE_CODE) from None

    async def _write_loop(self, peer: ChannelPeer) -> None:
        while True:
            # Authorization is checked before a message is taken, so a revoked reader
            # never consumes a message another reader would have received.
            await peer.wait_readable()
            if not self._is_authorized():
                raise _CloseConnection(code=status.WS_1008_POLICY_VIOLATION)
            message = await peer.receive()
            if message is END_OF_STREAM:
                raise _CloseConnection(code=status.WS_1000_NORMAL_CLOSURE)
            try:
                await self._websocket.send_bytes(cast(bytes, message))
            # The client is gone, but the read loop may still have messages it sent
            # before, the end of its direction included. That loop ends the connection.
            except WebSocketDisconnect:
                return

    async def _watch_disposal(self, peer: ChannelPeer) -> None:
        await peer.wait_disposed()
        raise _CloseConnection(code=CHANNEL_GONE_CLOSE_CODE)

    # Run only when the client's direction is the last one left: the read loop waits on
    # the client and would otherwise never notice nothing reads it any more.
    async def _watch_receiver_gone(self, peer: ChannelPeer) -> None:
        await peer.wait_receiver_gone()
        raise _CloseConnection(code=CHANNEL_GONE_CLOSE_CODE)

    async def _serve(self, peer: ChannelPeer) -> None:
        channel = peer.channel
        if not channel.has_work_left:
            await self._close(code=status.WS_1000_NORMAL_CLOSURE)
            return

        # The connection ends when one of its tasks raises. The socket is closed at most
        # once, and a client that disconnected cannot be sent a close at all.
        socket_ended = False
        try:
            async with asyncio.TaskGroup() as task_group:
                task_group.create_task(self._read_loop(peer=peer))
                # A drained outbound direction has nothing left to deliver, so a client
                # attaching again to continue the other direction is not closed at once.
                if channel.outbound_state in (
                    ChannelOutboundState.OPEN,
                    ChannelOutboundState.CLOSED,
                ):
                    task_group.create_task(self._write_loop(peer=peer))
                else:
                    task_group.create_task(self._watch_receiver_gone(peer=peer))
                task_group.create_task(self._watch_disposal(peer=peer))
        except* _ClientDisconnected, WebSocketDisconnect:
            socket_ended = True
        except* _CloseConnection as close_group:
            if not socket_ended:
                close_code = next(
                    exc.code
                    for exc in close_group.exceptions
                    if isinstance(exc, _CloseConnection)
                )
                # Disposal dominates: a write loop that saw the end of the stream
                # because the channel was disposed reports the disposal, not a drained
                # channel.
                if channel.is_disposed and close_code == status.WS_1000_NORMAL_CLOSURE:
                    close_code = CHANNEL_GONE_CLOSE_CODE
                await self._close(code=close_code)
                socket_ended = True
        # Anything else is a server defect: the client is told so with `1011` and the
        # error propagates to be logged.
        except* Exception:
            if not socket_ended:
                await self._close(code=status.WS_1011_INTERNAL_ERROR)
            raise

    async def run(self) -> None:
        # Re-checked after `websocket.accept()` so a revocation that landed during the
        # handshake is caught before the channel is attached.
        if not self._is_authorized():
            self._logger.info(
                "Closed channel WebSocket connection for {} after accept because its "
                "session or permission was revoked during handshake.",
                self._user,
            )
            await self._close(code=status.WS_1008_POLICY_VIOLATION)
            return

        try:
            peer = self._channels_service.attach(channel_id=self._channel_id)
        except ChannelNotFoundError:
            await self._close(code=CHANNEL_NOT_FOUND_CLOSE_CODE)
            return
        except ChannelAlreadyAttachedError:
            await self._close(code=CHANNEL_ALREADY_ATTACHED_CLOSE_CODE)
            return

        self._logger.info(
            "{} attached to channel {} over a WebSocket connection.",
            self._user,
            peer.channel,
        )
        try:
            await self._serve(peer=peer)
        finally:
            self._channels_service.detach(peer=peer)


class ChannelsWebsocketService:
    def __init__(
        self,
        channels_service: ChannelsService,
        users_service: UsersService,
        authorization_service: AuthorizationService,
    ):
        self._channels_service = channels_service
        self._users_service = users_service
        self._authorization_service = authorization_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self):
        return "Channels Websocket Service"

    def __repr__(self):
        return "ChannelsWebsocketService()"

    @log_and_propagate_error_on_service_method
    async def handle_connection(
        self, websocket: WebSocket, user: User, channel_id: str
    ) -> None:
        """Attaches an already accepted websocket as the peer of a channel and serves it.

        Each binary message from the client is one message delivered to the server, and
        each message the server sends is one binary message to the client. Before every
        message taken for the client and every client message delivered, the handler
        verifies that the user's session is still active and still holds
        `USE_CHANNELS_WEBSOCKET`; if not, it closes the socket with `1008`.

        The caller is responsible for authenticating, authorizing and accepting the
        websocket before calling this method.

        Args:
            websocket: An accepted websocket connection to serve.
            user: The authenticated user the connection belongs to.
            channel_id: The ID of the channel to attach to.
        """
        handler = _ChannelsWebsocketHandler(
            websocket=websocket,
            user=user,
            channel_id=channel_id,
            channels_service=self._channels_service,
            users_service=self._users_service,
            authorization_service=self._authorization_service,
            service_logger=self._logger,
        )
        await handler.run()
