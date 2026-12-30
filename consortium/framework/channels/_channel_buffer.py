import asyncio
from collections.abc import Callable

from consortium.api.models.channel_models import channel_message_cost
from consortium.framework._core.memory_bounded_buffer import MemoryBoundedBuffer
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelMessageTooLargeError,
)


# One direction of a channel: whole messages in order, counted in message bytes rather
# than Python object size. Every message costs at least one byte, so that empty messages
# cannot be queued without bound. A message larger than the capacity is rejected before it
# reaches the buffer, so the empty-buffer oversize exception of MemoryBoundedBuffer never
# applies here. A producer uses either `put`, which blocks it once the buffer is full
# (RELIABLE delivery), or `replace`, which keeps one message (LATEST delivery).
class ChannelBuffer(MemoryBoundedBuffer[bytes]):
    def __init__(self, capacity: int):
        super().__init__(entry_size=channel_message_cost, maximum_memory_size=capacity)
        self.capacity = capacity

    @property
    def buffered_bytes(self) -> int:
        return self._current_memory_size

    async def put(
        self,
        entry: bytes | bytearray,
        # 0 means put without waiting, None means no timeout
        timeout: float | None = None,
    ) -> None:
        await super().put(entry=self._check_entry(entry=entry), timeout=timeout)

    # Returns whether there was an unread message to replace.
    async def replace(self, entry: bytes | bytearray) -> bool:
        entry = self._check_entry(entry=entry)
        async with self._condition:
            if self._shutdown:
                raise asyncio.QueueShutDown
            has_replaced = bool(self._queue)
            self._queue.clear()
            self._queue.append(entry)
            self._current_memory_size = channel_message_cost(entry)
            self._condition.notify_all()
        return has_replaced

    def _check_entry(self, entry: bytes | bytearray) -> bytes:
        # Copied rather than buffered by reference: a bytearray is mutable, so keeping
        # one would let the producer rewrite a message it has already handed over.
        if type(entry) is not bytes:
            entry = bytes(entry)
        size = channel_message_cost(entry)
        if size > self.capacity:
            raise ChannelMessageTooLargeError(message_size=size, capacity=self.capacity)
        return entry

    # Returns what the next message costs once one is buffered, or 0 once the buffer has
    # ended, without taking anything, so a reader can decide whether it may take it first.
    # `replace` can change the next message whenever the reader awaits something else.
    async def wait_readable(self) -> int:
        async with self._condition:
            await self._condition.wait_for(lambda: self._queue or self._shutdown)
            return channel_message_cost(self._queue[0]) if self._queue else 0

    # Returns the space beyond `reserved()` once there is enough of it, or 0 once the
    # buffer has ended. Enough is a quarter of the capacity, so that a producer is not told
    # about every small message, or anything at all once the buffer is empty: a producer
    # with a message larger than what it was told about would otherwise wait forever.
    async def wait_space(self, reserved: Callable[[], int]) -> int:
        def space() -> int:
            return self.capacity - self._current_memory_size - reserved()

        def is_enough() -> bool:
            return space() > 0 and (space() >= self.capacity // 4 or not self._queue)

        async with self._condition:
            await self._condition.wait_for(lambda: is_enough() or self._shutdown)
            return 0 if self._shutdown else space()
