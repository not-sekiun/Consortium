import asyncio
import io
import uuid
from collections.abc import AsyncIterator

import pytest

from consortium.framework.agents._resource_limits import (
    SPOOL_TO_DISK_ABOVE,
    validate_size_limits,
)
from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskInputMessageModel,
)
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    PayloadTooLargeError,
)

pytestmark = pytest.mark.anyio


def _content(size: int) -> bytes:
    # Non-uniform on purpose so a truncated or misordered copy is visible in a comparison
    # rather than passing against an equally sized run of the same byte.
    return (b"consortium-payload-" * ((size // 19) + 1))[:size]


async def _source(*chunks: bytes) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


# Where a payload's bytes live is invisible on the read path. What spilling buys is that a
# spilled payload costs a task queue no memory, so that is what these tests observe: a
# queue whose budget is below the spill threshold is full after taking a resident payload
# at the threshold, and still has room after taking a spilled one.
async def _costs_queue_memory(payload: Payload) -> bool:
    queue = TaskMessagesQueue(maximum_memory_size=SPOOL_TO_DISK_ABOVE // 2)
    await queue.put(TaskInputMessageModel(task_id=uuid.uuid4(), payload=payload))
    return queue.full()


# Every constructor that takes a stream of bytes, from the same bytes. `max_size` is
# forwarded so the cap can be checked the same way across them.
async def _from_iterable(data: bytes, _tmp_path, **kwargs) -> Payload:
    return await Payload.from_async_iterable(_source(data), **kwargs)


async def _from_file(data: bytes, tmp_path, **kwargs) -> Payload:
    source = tmp_path / f"{uuid.uuid4().hex}.bin"
    source.write_bytes(data)
    return await Payload.from_file(source, **kwargs)


async def _from_file_like(data: bytes, _tmp_path, **kwargs) -> Payload:
    return await Payload.from_file_like(io.BytesIO(data), **kwargs)


_CONSTRUCTORS = pytest.mark.parametrize(
    "construct",
    [_from_iterable, _from_file, _from_file_like],
    ids=["async-iterable", "file", "file-like"],
)


# --- The framework's default limits ---------------------------------------------------


def test_validate_size_limits_rejects_a_threshold_at_or_above_the_queue_limit():
    # At or above the limit a single resident payload cannot fit in a queue's budget, so
    # the queue admits it only through its one-time oversize exception and then blocks.
    # Failing here turns that deadlock into an error at construction time.
    with pytest.raises(ValueError):
        validate_size_limits(queue_memory_limit=1024, spool_to_disk_above=1024)
    with pytest.raises(ValueError):
        validate_size_limits(queue_memory_limit=1024, spool_to_disk_above=2048)


# --- Spilling -------------------------------------------------------------------------


@_CONSTRUCTORS
@pytest.mark.parametrize(
    ("size", "spilled"),
    [(SPOOL_TO_DISK_ABOVE, False), (SPOOL_TO_DISK_ABOVE + 1, True)],
    ids=["at-threshold", "one-byte-over"],
)
async def test_every_constructor_spills_one_byte_past_the_threshold(
    construct, size, spilled, tmp_path
):
    data = _content(size)

    payload = await construct(data, tmp_path)

    assert payload.size == size
    assert await payload.read() == data
    assert await _costs_queue_memory(payload) is not spilled


# Chunk size is the transport's business. Spilling is decided by what the payload adds up
# to, so a stream of small chunks still rolls once their total crosses.
async def test_the_threshold_applies_to_the_total_not_to_a_single_chunk():
    chunk = _content(1024)
    chunks = [chunk] * ((SPOOL_TO_DISK_ABOVE // 1024) + 1)

    payload = await Payload.from_async_iterable(_source(*chunks))

    assert payload.size == len(chunk) * len(chunks)
    assert not await _costs_queue_memory(payload)


# from_bytes takes bytes the caller already holds, so there is nothing to spill: the
# payload cannot cost less memory than the argument it was handed.
async def test_from_bytes_is_always_resident():
    payload = Payload.from_bytes(_content(SPOOL_TO_DISK_ABOVE * 2))

    assert await _costs_queue_memory(payload)


# Spilling must be invisible to readers, including that reading does not consume: a
# payload is read and streamed any number of times whichever side of the threshold it
# landed on, and both ways agree.
@pytest.mark.parametrize(
    "size", [1024, SPOOL_TO_DISK_ABOVE + 1], ids=["resident", "spilled"]
)
async def test_a_payload_is_re_readable_and_streams_what_it_reads(size):
    data = _content(size)
    payload = await Payload.from_async_iterable(_source(data))

    for _ in range(2):
        assert await payload.read() == data
        assert b"".join([chunk async for chunk in payload]) == data


# --- The size cap is opt in -----------------------------------------------------------


# No `max_size` means no limit. With one, a payload of exactly the cap is admitted and
# anything larger is refused, with the cap reported so a transport can tell an agent what
# it may resend within.
@_CONSTRUCTORS
async def test_every_constructor_is_uncapped_by_default_and_honours_an_explicit_cap(
    construct, tmp_path
):
    data = _content(4096)

    assert (await construct(data, tmp_path)).size == 4096
    assert (await construct(data, tmp_path, max_size=4096)).size == 4096
    with pytest.raises(PayloadTooLargeError) as exc_info:
        await construct(data, tmp_path, max_size=1024)
    assert exc_info.value.detail == {"max_size": 1024}


async def test_an_explicit_cap_is_enforced_mid_stream():
    # The point of enforcing as bytes arrive is that an unbounded upload is refused
    # without being buffered first, so the source must be abandoned rather than drained.
    chunks = [_content(512)] * 100
    consumed: list[bytes] = []

    async def _counting_source():
        for chunk in chunks:
            consumed.append(chunk)
            yield chunk

    with pytest.raises(PayloadTooLargeError):
        await Payload.from_async_iterable(_counting_source(), max_size=1024)

    assert len(consumed) < len(chunks)


# --- from_file copies rather than referencing -----------------------------------------


async def test_from_file_survives_the_source_being_deleted(tmp_path):
    # The behaviour the copy exists for. A queued message may not be consumed for days,
    # and unlinking here also asserts the payload holds no descriptor on the file, which
    # on Windows would block the delete outright.
    source = tmp_path / "implant.bin"
    data = _content(4096)
    source.write_bytes(data)

    payload = await Payload.from_file(source)
    source.unlink()

    assert await payload.read() == data


async def test_from_file_snapshots_the_contents_at_construction(tmp_path):
    # Existence is not the only thing that can change between queueing and consumption.
    # A payload records the file an operator chose, not whatever later sits at the path.
    source = tmp_path / "notes.txt"
    source.write_bytes(b"original")

    payload = await Payload.from_file(source)
    source.write_bytes(b"replaced after the fact")

    assert await payload.read() == b"original"


async def test_from_file_leaves_a_spilled_source_writable_immediately(tmp_path):
    source = tmp_path / "held.bin"
    source.write_bytes(_content(SPOOL_TO_DISK_ABOVE * 2))

    payload = await Payload.from_file(source)

    # Opening for write would fail on Windows if the payload still held the file open.
    with open(source, "wb") as handle:
        handle.write(b"rewritten")
    assert payload.size == SPOOL_TO_DISK_ABOVE * 2


# The filename defaults to the file's own name, accepts a str path, and an explicit one
# wins. The content type is never inferred from the extension: a confidently wrong
# content type is worse than none, so it stays the caller's to declare.
@pytest.mark.parametrize(
    ("as_str", "filename", "expected"),
    [
        (False, None, "loader.exe"),
        (True, None, "loader.exe"),
        (False, "report.pdf", "report.pdf"),
    ],
    ids=["default", "str-path", "explicit"],
)
async def test_from_file_names_the_payload(tmp_path, as_str, filename, expected):
    source = tmp_path / "loader.exe"
    source.write_bytes(b"data")

    payload = await Payload.from_file(
        str(source) if as_str else source, filename=filename
    )

    assert payload.filename == expected
    assert payload.content_type is None
    assert await payload.read() == b"data"


async def test_from_file_raises_the_underlying_os_error(tmp_path):
    # Left unwrapped: the caller supplied the path, so the OS error already says what a
    # framework exception would have to restate.
    with pytest.raises(OSError):
        await Payload.from_file(tmp_path / "missing.bin")
    with pytest.raises(OSError):
        await Payload.from_file(tmp_path)


# --- from_file_like copies rather than referencing ------------------------------------


# The object's bytes are copied out from its current position, and the object is left
# open for its owner. It is not rewound: a caller that has already consumed a header is
# handing over the rest deliberately. Unlike a path, an open object has no name worth
# trusting, so nothing is inferred.
async def test_from_file_like_copies_from_the_current_position_and_leaves_it_open():
    fileobj = io.BytesIO(b"headerBODY")
    fileobj.read(6)

    payload = await Payload.from_file_like(fileobj)

    assert not fileobj.closed
    fileobj.close()
    assert await payload.read() == b"BODY"
    assert payload.filename is None
    assert payload.content_type is None


# --- Every constructor agrees ---------------------------------------------------------


async def test_every_constructor_produces_the_same_payload_for_the_same_bytes(tmp_path):
    data = _content(SPOOL_TO_DISK_ABOVE + 1)

    payloads = [
        Payload.from_bytes(data),
        await _from_iterable(data, tmp_path),
        await _from_file(data, tmp_path),
        await _from_file_like(data, tmp_path),
    ]

    for payload in payloads:
        assert payload.size == len(data)
        assert await payload.read() == data


# One payload can be in two messages, and so be read by two requests at the same time.
async def test_a_spilled_payload_can_be_read_from_several_places_at_once():
    content = _content(1024 * 1024)
    payload = await Payload.from_async_iterable(
        _source(content), spool_to_disk_above=1024
    )

    async def _stream() -> bytes:
        return b"".join([chunk async for chunk in payload])

    for _ in range(10):
        results = await asyncio.gather(
            payload.read(), _stream(), payload.read(), _stream()
        )
        assert [result == content for result in results] == [True] * 4

    chunks = []
    async for chunk in payload:
        chunks.append(chunk)
        assert await payload.read() == content
    assert b"".join(chunks) == content
