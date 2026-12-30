import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue

if TYPE_CHECKING:
    from consortium.framework.channels import ChannelPeer, ChannelSpec, OpenChannel


class ChannelsServiceProtocol(Protocol):
    """Owns every open channel on the server.

    Any server-side code may open a channel and hand its `channel_id` to clients through
    its own API. A client attaches to it as its peer over the channels websocket.
    Opening a channel emits a `CHANNEL_OPENED` event and disposing one emits a
    `CHANNEL_DISPOSED` event, each carrying the channel's metadata.
    """

    @abstractmethod
    def open(self, spec: ChannelSpec, data: dict[str, JsonValue]) -> OpenChannel:
        """Open a channel from a spec and register it so a peer can attach.

        A `RELIABLE` channel that nobody drains blocks its sender once `capacity` bytes
        are buffered. A `LATEST` channel never blocks it. The opener disposes the channel when it no longer needs it. One it
        has closed is disposed without it when a peer detaches after reading everything,
        so look the channel up with `find` before disposing it.

        Args:
            spec: The spec to open.
            data: Free-form metadata to carry with the channel. Never interpreted by
                the framework.

        Returns:
            The open channel, the server-side end.
        """

    @abstractmethod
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

    @abstractmethod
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

    @abstractmethod
    def detach(self, peer: ChannelPeer) -> None:
        """Release a peer's attachment, so another peer may attach. Idempotent.

        Detach once no operation of the peer is pending. This disposes the channel if it
        is finished: the server closed its direction, the client received everything,
        and nothing on the server reads what a client sends.

        Args:
            peer: The peer that `attach` returned.
        """

    @abstractmethod
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[OpenChannel]:
        """Returns the open channels that match every filter, paged.

        Without arguments, every open channel is returned. They are always in the order
        they were opened.

        Args:
            ids: Only channels with these IDs. An empty collection matches no channels.
                IDs that no channel has, and values that are not valid UUIDs, are left
                out.
            id_prefix: Only channels whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no channels.
            search: A channel has no text to search, so no channel matches any value.
            limit: The most channels to return. When `None`, all matching channels are
                returned.
            offset: How many matching channels to skip. Channels opened or ended between
                two calls can shift a page.

        Returns:
            The matching channels. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def get(self, channel_id: str | uuid.UUID) -> OpenChannel:
        """Returns an open channel by its ID.

        Args:
            channel_id: The ID of the channel.

        Returns:
            The open channel.

        Raises:
            ChannelNotFoundError: If no open channel has the given ID.
        """

    @abstractmethod
    def find(self, channel_id: str | uuid.UUID) -> OpenChannel | None:
        """Find an open channel by its ID.

        Args:
            channel_id: The ID of the channel.

        Returns:
            The open channel, or `None` if `channel_id` is not a valid UUID or no open
            channel has it.
        """
