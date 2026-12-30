import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket, WebSocketDisconnect, status
from loguru import logger
from pydantic import TypeAdapter, ValidationError
from starlette.types import Message

from consortium.api.models.channel_models import (
    ChannelCreditMessageModel,
    ClientChannelControlMessageModel,
)
from consortium.api.models.enums import (
    ChannelOutboundState,
    UserPermissions,
)
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.channels import END_OF_STREAM, ChannelPeer
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelClosedError,
    ChannelCreditExceededError,
    ChannelReceiverGoneError,
)
from consortium.framework.service_exceptions.channels_service_exceptions import (
    ChannelAlreadyAttachedError,
    ChannelNotFoundError,
)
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

# How long a client may take nothing off the connection while the server has something to
# send. Pings do not end such a connection: closing it waits for the client as well.
_SEND_TIMEOUT_SECONDS = 60

# A client that sends and receives nothing would otherwise keep the channel, which has only
# one peer, after its access was revoked.
_SECONDS_BETWEEN_AUTHORIZATION_CHECKS = 5

_client_control_message_adapter: TypeAdapter[ClientChannelControlMessageModel] = (
    TypeAdapter(ClientChannelControlMessageModel)
)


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
        # What the client allows the server to send and the server has not sent yet.
        self._outbound_credit = 0
        self._outbound_credit_granted = asyncio.Event()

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

    # Returns False once the client is gone. The caller then stops without ending the
    # connection: the read loop may still have messages the client sent before, the end of
    # its input included, and ends the connection after them.
    async def _send(self, message: Message) -> bool:
        try:
            async with asyncio.timeout(_SEND_TIMEOUT_SECONDS):
                await self._websocket.send(message)
        except WebSocketDisconnect:
            return False
        except TimeoutError:
            raise _ClientDisconnected from None
        return True

    # Never waits for the capability to read: whatever the client sends must be seen at
    # once, its end of input, its disconnect and its ping replies included, and all of them
    # arrive in order behind its messages. The credit it is given sees to that.
    async def _read_loop(self, peer: ChannelPeer) -> None:
        while True:
            message = await self._websocket.receive()
            if message["type"] == "websocket.disconnect":
                raise _ClientDisconnected
            if not self._is_authorized():
                raise _CloseConnection(code=status.WS_1008_POLICY_VIOLATION)
            text = message.get("text")
            if text is not None:
                await self._handle_control_message(peer=peer, text=text)
                continue
            if not peer.channel.spec.direction.has_inbound:
                raise _CloseConnection(code=status.WS_1003_UNSUPPORTED_DATA)
            try:
                await peer.send(message=message["bytes"])
            except ChannelCreditExceededError:
                raise _CloseConnection(code=status.WS_1009_MESSAGE_TOO_BIG) from None
            except ChannelReceiverGoneError, ChannelClosedError:
                raise _CloseConnection(code=CHANNEL_GONE_CLOSE_CODE) from None

    async def _handle_control_message(self, peer: ChannelPeer, text: str) -> None:
        channel = peer.channel
        try:
            control = _client_control_message_adapter.validate_json(text)
        except ValidationError:
            raise _CloseConnection(code=status.WS_1003_UNSUPPORTED_DATA) from None
        is_credit = isinstance(control, ChannelCreditMessageModel)
        if not (
            channel.spec.direction.has_outbound
            if is_credit
            else channel.spec.direction.has_inbound
        ):
            raise _CloseConnection(code=status.WS_1003_UNSUPPORTED_DATA)
        if is_credit:
            self._outbound_credit += control.bytes
            self._outbound_credit_granted.set()
            return
        await peer.close_inbound()
        if not channel.has_work_left:
            raise _CloseConnection(code=status.WS_1000_NORMAL_CLOSURE)

    async def _write_loop(self, peer: ChannelPeer) -> None:
        while True:
            # Asked again after every wait, as a LATEST message can have been replaced by
            # a larger one.
            while (cost := await peer.wait_readable()) > self._outbound_credit:
                self._outbound_credit_granted.clear()
                await self._outbound_credit_granted.wait()
            # Nothing is taken before the client may have it, so what a revoked or slow
            # reader does not get is left for the next one.
            if not self._is_authorized():
                raise _CloseConnection(code=status.WS_1008_POLICY_VIOLATION)
            message = await peer.receive()
            if message is END_OF_STREAM:
                raise _CloseConnection(code=status.WS_1000_NORMAL_CLOSURE)
            self._outbound_credit -= cost
            if not await self._send(
                message={"type": "websocket.send", "bytes": message}
            ):
                return

    # Tells the client how much more it may send, as the capability reads.
    async def _credit_loop(self, peer: ChannelPeer) -> None:
        while credit := await peer.wait_credit():
            text = ChannelCreditMessageModel(bytes=credit).model_dump_json()
            if not await self._send(message={"type": "websocket.send", "text": text}):
                return

    async def _watch_authorization(self) -> None:
        while self._is_authorized():
            await asyncio.sleep(_SECONDS_BETWEEN_AUTHORIZATION_CHECKS)
        raise _CloseConnection(code=status.WS_1008_POLICY_VIOLATION)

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
                if channel.spec.direction.has_inbound:
                    task_group.create_task(self._credit_loop(peer=peer))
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
                task_group.create_task(self._watch_authorization())
        except* _ClientDisconnected:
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
        each message the server sends is one binary message to the client. Text messages
        control the connection: either side allows the other to send more, and the client
        ends its input. Before every message taken for the client, on every message the
        client sends and every 5 seconds, the handler verifies that the user's session is
        still active and still holds `USE_CHANNELS_WEBSOCKET`; if not, it closes the socket
        with `1008`.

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
