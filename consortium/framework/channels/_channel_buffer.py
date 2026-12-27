from consortium.framework._core.memory_bounded_buffer import MemoryBoundedBuffer
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelMessageTooLargeError,
)


# Every message costs at least one byte, so an empty message is valid but not free: a
# producer cannot queue empty messages without bound.
def _message_size(message: bytes) -> int:
    return max(len(message), 1)


# One direction of a channel: whole messages in order, counted in message bytes rather
# than Python object size. A message larger than the capacity is rejected before it
# reaches the buffer, so the empty-buffer oversize exception of MemoryBoundedBuffer never
# applies here. Blocks the producer once full (RELIABLE delivery).
class ChannelBuffer(MemoryBoundedBuffer[bytes]):
    def __init__(self, capacity: int):
        super().__init__(entry_size=_message_size, maximum_memory_size=capacity)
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
        # Copied rather than buffered by reference: a bytearray is mutable, so keeping
        # one would let the producer rewrite a message it has already handed over.
        if type(entry) is not bytes:
            entry = bytes(entry)
        size = _message_size(entry)
        if size > self.capacity:
            raise ChannelMessageTooLargeError(message_size=size, capacity=self.capacity)
        await super().put(entry=entry, timeout=timeout)

    # Returns once a message is buffered or the buffer has ended, without taking
    # anything, so a reader can decide whether it may take the next message first.
    async def wait_readable(self) -> None:
        async with self._condition:
            await self._condition.wait_for(
                lambda: not self._queue.empty() or self._shutdown
            )

    # Returns once `entry` fits or the buffer has ended, without putting it, so a sole
    # producer can decide whether it may still put it. Space only grows while nobody else
    # puts, so the put that follows does not wait.
    async def wait_writable(self, entry: bytes) -> None:
        size = _message_size(entry)
        async with self._condition:
            await self._condition.wait_for(
                lambda: self._can_fit(size) or self._shutdown
            )
