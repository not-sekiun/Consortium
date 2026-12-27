import asyncio
import uuid

import orjson
import pytest

from consortium.framework.agents import _task_messages_queue
from consortium.framework.agents._task_messages_queue import (
    END_OF_STREAM,
    TaskMessagesQueue,
)
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskInputMessageModel,
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)

pytestmark = pytest.mark.anyio

# The queue holds the wire form of a message, not the model that was put on it, so a
# message that goes through it comes back as an equal instance rather than the same
# object. Every assertion here is on equality for that reason: an identity assertion
# would be asserting the queue does not serialize.


def _input() -> TaskInputMessageModel:
    return TaskInputMessageModel(task_id=uuid.uuid4(), data={"k": "v"})


def _launch() -> TaskLaunchMessageModel:
    return TaskLaunchMessageModel(
        task_id=uuid.uuid4(),
        command="list_processes",
        arguments={"filter": "svchost", "limit": 20},
        data={"nested": {"list": [1, 2.5, True, None, "text"]}},
    )


def _output() -> TaskOutputMessageModel:
    return TaskOutputMessageModel(
        task_id=uuid.uuid4(),
        success=True,
        message="ok",
        data={"records": [{"pid": index} for index in range(5)]},
    )


# --- messages ---


# A single queue carries more than one message type (an outbox holds launches and inputs),
# and the types overlap: an output blob validates as an input message, since extra keys
# are ignored and every field but task_id has a default. The queue has to hand back each
# message as the type it was given, not guess from the blob. The launch case matters
# beyond equality: the QUEUED -> RUNNING transition is an isinstance check on it.
async def test_messages_come_back_equal_in_order_and_as_the_type_they_were_put_as():
    queue = TaskMessagesQueue()
    messages = [_launch(), _input(), _output()]
    for message in messages:
        await queue.put(message)

    for message in messages:
        received = await queue.get()
        assert type(received) is type(message)
        assert received == message


# A 160 bit certificate serial: orjson refuses to encode it, which is what the encoder's
# fallback exists for, and decoding it through orjson would silently degrade it to a
# float. It is an identifier that gets compared and looked up, so it has to survive the
# queue bit for bit.
async def test_integers_beyond_64_bits_survive_the_queue_exactly():
    serial = 4324402459395946597462245728957861835611784311
    message = TaskOutputMessageModel(
        task_id=uuid.uuid4(), success=True, data={"serial": serial}
    )
    with pytest.raises(TypeError):
        orjson.dumps(message.to_json())
    queue = TaskMessagesQueue()

    await queue.put(message)
    received = await queue.get()

    assert received.data["serial"] == serial
    assert type(received.data["serial"]) is int


# A payload's bytes stay out of the blob and the payload is carried by reference, so the
# same object comes back out and is still readable, however it is backed. The spooled
# case is the one that matters: its bytes are in a temporary file whose lifetime is the
# payload's, so serializing a copy would be both wasteful and wrong.
async def test_payloads_are_carried_by_reference():
    async def _chunks():
        yield b"spilled to disk"

    queue = TaskMessagesQueue()
    in_memory = Payload.from_bytes(b"resident")
    spooled = await Payload.from_async_iterable(_chunks(), spool_to_disk_above=1)
    for payload in (in_memory, spooled):
        await queue.put(TaskInputMessageModel(task_id=uuid.uuid4(), payload=payload))

    for payload, data in ((in_memory, b"resident"), (spooled, b"spilled to disk")):
        received = await queue.get()
        assert received.payload is payload
        assert await received.payload.read() == data


# --- end of stream ---


# An open empty queue is a transient "nothing yet" and times out. Once shut down the same
# queue reports END_OF_STREAM instead, so the two are never conflated.
async def test_an_empty_queue_times_out_while_open_and_ends_once_shut_down():
    queue = TaskMessagesQueue()

    for timeout in (0, 0.01):
        with pytest.raises(TimeoutError):
            await queue.get(timeout=timeout)

    await queue.shutdown()

    assert await queue.get(timeout=0) is END_OF_STREAM


# A graceful shutdown still serves buffered messages first, and end of stream is only
# reported once the backlog is drained. From then on it is terminal.
async def test_a_graceful_shutdown_drains_before_ending():
    queue = TaskMessagesQueue()
    first, second = _input(), _input()
    await queue.put(first)
    await queue.put(second)

    await queue.shutdown()

    assert not queue.is_at_end_of_stream()
    assert await queue.get() == first
    assert await queue.get() == second
    assert queue.is_at_end_of_stream()
    assert await queue.get() is END_OF_STREAM
    assert await queue.get() is END_OF_STREAM


async def test_an_immediate_shutdown_drops_buffered_messages():
    queue = TaskMessagesQueue()
    await queue.put(_input())

    await queue.shutdown(immediate=True)

    assert queue.is_at_end_of_stream()
    assert await queue.get() is END_OF_STREAM


# What confirms a delivery can take a while. A message dropped in the meantime is not
# delivered, and does not count as one.
async def test_a_message_dropped_while_its_delivery_is_confirmed_is_not_delivered():
    queue = TaskMessagesQueue()
    await queue.put(TaskLaunchMessageModel(task_id=uuid.uuid4(), command="ping"))
    confirming, confirm = asyncio.Event(), asyncio.Event()

    async def _confirm(_):
        confirming.set()
        await confirm.wait()

    getter = asyncio.create_task(queue.get(before_dequeue=_confirm))
    await confirming.wait()
    shutdown = asyncio.create_task(queue.shutdown(immediate=True))
    await asyncio.sleep(0)
    confirm.set()

    assert await asyncio.wait_for(getter, timeout=1) is END_OF_STREAM
    await asyncio.wait_for(shutdown, timeout=1)
    assert not queue.launch_delivered


# A consumer already blocked in get() is woken by the next put, or by a shutdown out from
# under it, rather than hanging forever.
@pytest.mark.parametrize("wake_with", ["put", "shutdown"])
async def test_a_blocked_get_is_woken(wake_with):
    queue = TaskMessagesQueue()
    message = _input()
    getter = asyncio.create_task(queue.get(timeout=None))
    await asyncio.sleep(0)
    assert not getter.done()

    if wake_with == "put":
        await queue.put(message)
    else:
        await queue.shutdown()

    expected = message if wake_with == "put" else END_OF_STREAM
    assert await asyncio.wait_for(getter, timeout=1) == expected


# --- memory budget ---


# A put blocks while the queue is over budget and goes through once a get frees space.
# The one exception: an empty queue admits a message larger than its whole budget, since
# such a message could never fit anywhere and its producer would otherwise block forever.
# Repeating the cycle shows the accounting returns to empty when drained.
async def test_put_applies_back_pressure_and_admits_oversize_only_when_empty():
    queue = TaskMessagesQueue(maximum_memory_size=1)

    for _ in range(3):
        message = _output()
        await queue.put(message, timeout=0)
        assert queue.full()
        with pytest.raises(TimeoutError):
            await queue.put(_input(), timeout=0)

        assert await queue.get() == message
        assert not queue.full()


# A payload held in memory is charged against the budget in full; one spilled to disk
# holds nothing in memory, so it costs only its small wrapper. That is what lets the
# payload cap exceed a queue's memory budget.
@pytest.mark.parametrize("spooled", [False, True], ids=["resident", "spooled"])
async def test_only_resident_payload_bytes_count_against_the_budget(spooled):
    data = b"x" * (64 * 1024)

    async def _chunks():
        yield data

    payload = (
        await Payload.from_async_iterable(_chunks(), spool_to_disk_above=1)
        if spooled
        else Payload.from_bytes(data)
    )
    queue = TaskMessagesQueue(maximum_memory_size=32 * 1024)

    await queue.put(TaskInputMessageModel(task_id=uuid.uuid4(), payload=payload))

    assert queue.full() is not spooled


async def test_maximum_items_bounds_spooled_payloads_and_rejects_non_positive():
    with pytest.raises(ValueError):
        TaskMessagesQueue(maximum_items=0)
    with pytest.raises(ValueError):
        TaskMessagesQueue(maximum_items=-1)

    async def _chunks():
        yield b"x" * 1024

    queue = TaskMessagesQueue(maximum_memory_size=32 * 1024, maximum_items=2)
    first = TaskInputMessageModel(
        task_id=uuid.uuid4(),
        payload=await Payload.from_async_iterable(
            source=_chunks(), spool_to_disk_above=1
        ),
    )
    second = TaskInputMessageModel(
        task_id=uuid.uuid4(),
        payload=await Payload.from_async_iterable(
            source=_chunks(), spool_to_disk_above=1
        ),
    )
    third = TaskInputMessageModel(
        task_id=uuid.uuid4(),
        payload=await Payload.from_async_iterable(
            source=_chunks(), spool_to_disk_above=1
        ),
    )
    assert first.payload._resident_size == 0

    await queue.put(task_message=first, timeout=0)
    assert not queue.full()
    await queue.put(task_message=second, timeout=0)
    assert queue.full()
    with pytest.raises(TimeoutError):
        await queue.put(task_message=third, timeout=0)

    assert await queue.get(timeout=0) == first
    assert not queue.full()
    await queue.put(task_message=third, timeout=0)
    assert queue.full()


async def test_get_with_before_dequeue_decodes_each_message_once(monkeypatch):
    queue = TaskMessagesQueue()
    message = _launch()
    await queue.put(task_message=message)

    # No public surface exposes internal decode count, so wrap the module helper.
    decode_calls = 0
    original_decode = _task_messages_queue._decode_task_message

    def _counting_decode(*args, **kwargs):
        nonlocal decode_calls
        decode_calls += 1
        return original_decode(*args, **kwargs)

    monkeypatch.setattr(_task_messages_queue, "_decode_task_message", _counting_decode)
    seen = []

    async def _confirm(decoded):
        seen.append(decoded)

    received = await queue.get(before_dequeue=_confirm)

    assert decode_calls == 1
    assert seen == [message]
    assert received is seen[0]
