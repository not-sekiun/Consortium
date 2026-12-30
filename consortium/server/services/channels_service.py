import uuid
from collections.abc import Collection

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import (
    ChannelInboundState,
    ChannelOutboundState,
    EventType,
)
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.channels import ChannelPeer, ChannelSpec, OpenChannel
from consortium.framework.service_exceptions.channels_service_exceptions import (
    ChannelAlreadyAttachedError,
    ChannelNotFoundError,
)
from consortium.framework.services.channels_service import (
    ChannelsServiceProtocol,
)
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, normalize_uuid


# Every method is synchronous on purpose: each is a dict operation plus flag changes with
# no await, so it is atomic on the event loop and callable from synchronous code such as
# agent removal and task done callbacks. Events are therefore sent in the background.
class ChannelsService(ChannelsServiceProtocol):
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
        channel = OpenChannel(spec=spec, data=data)
        self._channels[str(channel.channel_id)] = channel
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.CHANNEL_OPENED,
                message=f"Opened channel: {channel}",
                data=channel.to_json(),
            )
        )
        self._logger.debug("Opened channel {}", channel)
        return channel

    @log_and_propagate_error_on_service_method
    def dispose(self, channel_id: str | uuid.UUID) -> None:
        channel = self._channels.pop(self._require_registered(channel_id=channel_id))
        channel._mark_disposed()
        run_async_background_task(coroutine=channel._discard_buffers())
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.CHANNEL_DISPOSED,
                message=f"Disposed channel: {channel}",
                data=channel.to_json(),
            )
        )
        self._logger.debug("Disposed channel {}", channel)

    @log_and_propagate_error_on_service_method
    def attach(self, channel_id: str | uuid.UUID) -> ChannelPeer:
        channel = self._channels[self._require_registered(channel_id=channel_id)]
        if channel.is_attached:
            raise ChannelAlreadyAttachedError(channel_id=channel.channel_id)
        peer = channel._attach()
        self._logger.debug("Attached a peer to channel {}", channel)
        return peer

    @log_and_propagate_error_on_service_method
    def detach(self, peer: ChannelPeer) -> None:
        peer._detach()
        self.dispose_if_finished(channel=peer.channel)

    # Only once the server is done with both directions: a channel must not go while the
    # code that opened it still uses it. Not while a peer is attached either, which would
    # see the channel vanish instead of ending normally.
    def dispose_if_finished(self, channel: OpenChannel) -> None:
        if (
            not channel.is_disposed
            and not channel.is_attached
            and channel.outbound_state in (None, ChannelOutboundState.DRAINED)
            and channel.inbound_state in (None, ChannelInboundState.RECEIVER_GONE)
        ):
            self.dispose(channel_id=channel.channel_id)

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[OpenChannel]:
        return filter_sort_and_page_items(
            items=self._channels.values(),
            get_id=lambda channel: channel.channel_id,
            get_search_texts=lambda channel: (),
            sort_keys={},
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=None,
            limit=limit,
            offset=offset,
        )

    @log_and_propagate_error_on_service_method
    def get(self, channel_id: str | uuid.UUID) -> OpenChannel:
        return self._channels[self._require_registered(channel_id=channel_id)]

    def find(self, channel_id: str | uuid.UUID) -> OpenChannel | None:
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
