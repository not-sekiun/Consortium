import uuid

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import (
    ChannelInboundState,
    ChannelOutboundState,
    EventType,
)
from consortium.framework.channels import ChannelPeer, ChannelSpec, OpenChannel
from consortium.server.exceptions.service_exceptions.channels_service_exceptions import (
    ChannelAlreadyAttachedError,
    ChannelNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, normalize_uuid


# Every method is synchronous on purpose: each is a dict operation plus flag changes with
# no await, so it is atomic on the event loop and callable from synchronous code such as
# agent removal and task done callbacks. Events are therefore sent in the background.
class ChannelsService:
    """Owns every open channel on the server.

    Any server-side code may open a channel and hand its `channel_id` to clients through
    its own API. A client attaches to it as its peer over the channels websocket.
    Opening a channel emits a `CHANNEL_OPENED` event and disposing one emits a
    `CHANNEL_DISPOSED` event, each carrying the channel's metadata.
    """

    def __init__(self, events_service: EventsService):
        self._events_service = events_service
        self._channels: dict[str, OpenChannel] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self):
        return "ChannelsService"

    def __repr__(self):
        return "ChannelsService()"

    @log_and_propagate_error_on_service_method
    def open(self, spec: ChannelSpec, data: dict[str, JsonValue]) -> OpenChannel:
        """Open a channel from a spec and register it so a peer can attach.

        A `RELIABLE` channel that nobody drains blocks its sender once `capacity` bytes
        are buffered. The opener disposes the channel when it no longer needs it. One it
        has closed is disposed without it when a peer detaches after reading everything,
        so look the channel up with `find_channel` before disposing it.

        Args:
            spec: The spec to open.
            data: Free-form metadata to carry with the channel. Never interpreted by
                the framework.

        Returns:
            The open channel, the server-side end.
        """
        channel = OpenChannel(spec=spec, data=data)
        self._channels[str(channel.channel_id)] = channel
        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.CHANNEL_OPENED,
                message=f"Opened channel: {channel}",
                data=channel.to_json(),
            )
        )
        self._logger.debug("Opened channel {}", channel)
        return channel

    @log_and_propagate_error_on_service_method
    def dispose(self, channel_id: str | uuid.UUID) -> None:
        """Dispose a channel: unregister it and discard anything buffered.

        Terminal. The channel is marked disposed before this returns, which wakes an
        attached peer. Server-side waiters are woken shortly after: a pending `get`
        returns `END_OF_STREAM` and a pending `put` raises `ChannelClosedError`.

        Args:
            channel_id: The ID of the channel to dispose.

        Raises:
            ChannelNotFoundError: If no open channel has the given ID.
        """
        channel = self._channels.pop(self._require_registered(channel_id=channel_id))
        channel._mark_disposed()
        run_async_background_task(coroutine=channel._discard_buffers())
        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.CHANNEL_DISPOSED,
                message=f"Disposed channel: {channel}",
                data=channel.to_json(),
            )
        )
        self._logger.debug("Disposed channel {}", channel)

    @log_and_propagate_error_on_service_method
    def attach(self, channel_id: str | uuid.UUID) -> ChannelPeer:
        """Attach as the peer of a channel. A channel has at most one peer at a time.

        Args:
            channel_id: The ID of the channel to attach to.

        Returns:
            The client-side end of the channel. Release it with `detach`.

        Raises:
            ChannelNotFoundError: If no open channel has the given ID.
            ChannelAlreadyAttachedError: If a peer is already attached.
        """
        channel = self._channels[self._require_registered(channel_id=channel_id)]
        if channel.is_attached:
            raise ChannelAlreadyAttachedError(channel_id=channel.channel_id)
        peer = channel._attach()
        self._logger.debug("Attached a peer to channel {}", channel)
        return peer

    @log_and_propagate_error_on_service_method
    def detach(self, peer: ChannelPeer) -> None:
        """Release a peer's attachment, so another peer may attach. Idempotent.

        Detach once no operation of the peer is pending. This disposes the channel if it
        is finished: the server closed its direction, the client received everything, and
        nothing on the server reads what a client sends.

        Args:
            peer: The peer that `attach` returned.
        """
        peer._detach()
        self._dispose_if_finished(channel=peer.channel)

    # Only once the server is done with both directions: a channel must not go while the
    # code that opened it still uses it. Not while a peer is attached either, which would
    # see the channel vanish instead of ending normally.
    def _dispose_if_finished(self, channel: OpenChannel) -> None:
        if (
            not channel.is_disposed
            and not channel.is_attached
            and channel.outbound_state in (None, ChannelOutboundState.DRAINED)
            and channel.inbound_state in (None, ChannelInboundState.RECEIVER_GONE)
        ):
            self.dispose(channel_id=channel.channel_id)

    @log_and_propagate_error_on_service_method
    def list_channels(self) -> list[OpenChannel]:
        """Returns every open channel.

        Returns:
            The open channels, in the order they were opened.
        """
        return list(self._channels.values())

    @log_and_propagate_error_on_service_method
    def get_channel(self, channel_id: str | uuid.UUID) -> OpenChannel:
        """Returns an open channel by its ID.

        Args:
            channel_id: The ID of the channel.

        Returns:
            The open channel.

        Raises:
            ChannelNotFoundError: If no open channel has the given ID.
        """
        return self._channels[self._require_registered(channel_id=channel_id)]

    def find_channel(self, channel_id: str | uuid.UUID) -> OpenChannel | None:
        """Find an open channel by its ID.

        Args:
            channel_id: The ID of the channel.

        Returns:
            The open channel, or `None` if `channel_id` is not a valid UUID or no open
            channel has it.
        """
        normalized_channel_id = canonicalize_uuid(value=channel_id)
        if normalized_channel_id is None:
            return None
        return self._channels.get(normalized_channel_id)

    def _require_registered(self, channel_id: str | uuid.UUID) -> str:
        normalized_channel_id = canonicalize_uuid(value=channel_id)
        if normalized_channel_id is None or normalized_channel_id not in self._channels:
            raise ChannelNotFoundError(
                channel_id=normalized_channel_id or normalize_uuid(value=channel_id)
            )
        return normalized_channel_id
