import asyncio

import pytest

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks._event import Event
from consortium.server.exceptions.service_exceptions.events_service_exceptions import (
    EventHandlerAlreadyRegisteredError,
)
from consortium.server.services.events_service import EventsService

# The events service accepts both async and sync handlers and adapts them uniformly.
# A sync handler runs inline on the event loop, but a raise from one must still be
# contained to itself rather than aborting the whole fan-out while arguments are built.


@pytest.mark.anyio
async def test_sync_handler_receives_the_event():
    service = EventsService()
    received = []

    def handler(event: Event) -> None:
        received.append(event)

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)

    await service.trigger_event(EventType.START_SERVER, message="hello")

    assert len(received) == 1
    assert received[0].message == "hello"


@pytest.mark.anyio
async def test_sync_handler_raise_does_not_stop_sibling_handlers():
    service = EventsService()
    received = []

    def failing_handler(event: Event) -> None:
        raise ValueError("boom")

    def sibling_handler(event: Event) -> None:
        received.append(event)

    service.register_event_handler_to_event_type(
        EventType.START_SERVER, failing_handler
    )
    service.register_event_handler_to_event_type(
        EventType.START_SERVER, sibling_handler
    )

    with pytest.raises(ExceptionGroup) as exc_info:
        await service.trigger_event(EventType.START_SERVER)

    # The sibling still ran despite the other handler raising.
    assert len(received) == 1
    assert any(isinstance(error, ValueError) for error in exc_info.value.exceptions)


def test_unhashable_handler_leaves_both_indices_untouched():
    # The reverse index hashes the handler, so it is updated first: an unhashable
    # handler must not end up in one structure but not the other. A bound method is
    # not the case to test here, since 3.14 hashes one by its __self__'s address and
    # so never raises; a callable object that is itself unhashable still does.
    service = EventsService()

    class UnhashableHandler:
        __hash__ = None

        def __call__(self, event: Event) -> None:
            pass

    handler = UnhashableHandler()

    with pytest.raises(TypeError):
        service.register_event_handler_to_event_type(EventType.START_SERVER, handler)

    assert (
        service.get_registered_event_handlers_from_event_type(EventType.START_SERVER)
        == []
    )


def test_registering_the_same_handler_twice_is_rejected():
    service = EventsService()

    async def handler(event: Event) -> None:
        pass

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    with pytest.raises(EventHandlerAlreadyRegisteredError):
        service.register_event_handler_to_event_type(EventType.START_SERVER, handler)

    assert service.get_registered_event_handlers_from_event_type(
        EventType.START_SERVER
    ) == [handler]


# Deregistering a handler, and waiting for what of it is running. This is what lets an
# event hook be torn down with no handler of it running during or after its teardown.


async def _until(predicate, timeout: float = 2) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


def _no_leftovers(service: EventsService) -> bool:
    return not service._in_flight_invocations and not service._in_flight_finished


@pytest.mark.anyio
async def test_a_handler_deregistered_after_the_trigger_but_before_it_runs_is_not_run():
    service = EventsService()
    received = []

    async def handler(event: Event) -> None:
        received.append(event)

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    # Inside `trigger_event` the handlers are listed, and `gather` starts them a tick
    # later: deregister in between.
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    await asyncio.sleep(0)
    service.deregister_event_handler_from_all_event_types(handler)
    await trigger

    assert received == []
    assert _no_leftovers(service)


@pytest.mark.anyio
async def test_deregister_and_wait_waits_for_the_running_invocation():
    service = EventsService()
    gate = asyncio.Event()
    entered = []
    finished = []

    async def handler(event: Event) -> None:
        entered.append(event.event_type)
        await gate.wait()
        finished.append(event.event_type)

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    service.register_event_handler_to_event_type(EventType.STOP_SERVER, handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    await _until(lambda: entered)

    wait = asyncio.create_task(
        service.deregister_event_handler_from_all_event_types_and_wait(handler)
    )
    await asyncio.sleep(0.01)
    assert not wait.done()
    # Deregistered already: a trigger while it waits does not reach the handler.
    await service.trigger_event(EventType.STOP_SERVER)
    assert entered == [EventType.START_SERVER]

    gate.set()
    removed, drained = await wait
    await trigger

    assert drained is True
    assert set(removed) == {EventType.START_SERVER, EventType.STOP_SERVER}
    assert finished == [EventType.START_SERVER]
    assert service.get_event_types_from_registered_event_handler(handler) == []
    assert _no_leftovers(service)


@pytest.mark.anyio
async def test_deregister_and_wait_gives_up_after_its_timeout():
    service = EventsService()
    gate = asyncio.Event()
    entered = []

    async def handler(event: Event) -> None:
        entered.append(event)
        await gate.wait()

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    await _until(lambda: entered)

    (
        removed,
        drained,
    ) = await service.deregister_event_handler_from_all_event_types_and_wait(
        handler, timeout=0.01
    )

    # Returned, not raised: nothing is logged as an unhandled error.
    assert (removed, drained) == ([EventType.START_SERVER], False)
    assert service.get_event_types_from_registered_event_handler(handler) == []
    gate.set()
    await trigger
    assert _no_leftovers(service)


@pytest.mark.anyio
async def test_a_running_invocation_that_subscribes_again_is_undone():
    service = EventsService()
    gate = asyncio.Event()
    entered = []

    async def handler(event: Event) -> None:
        entered.append(event)
        await gate.wait()
        service.register_event_handler_to_event_type(EventType.STOP_SERVER, handler)

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    await _until(lambda: entered)

    wait = asyncio.create_task(
        service.deregister_event_handler_from_all_event_types_and_wait(handler)
    )
    await asyncio.sleep(0)
    gate.set()
    removed, drained = await wait
    await trigger

    assert drained is True
    assert set(removed) == {EventType.START_SERVER, EventType.STOP_SERVER}
    assert service.get_event_types_from_registered_event_handler(handler) == []


@pytest.mark.anyio
async def test_a_handler_deregistering_itself_waits_only_for_its_other_invocations():
    service = EventsService()
    other_gate = asyncio.Event()
    results = []

    async def handler(event: Event) -> None:
        if event.message == "other":
            await other_gate.wait()
            return
        # Waiting for its own invocation would never end.
        results.append(
            await service.deregister_event_handler_from_all_event_types_and_wait(
                handler, timeout=2
            )
        )

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    other = asyncio.create_task(
        service.trigger_event(EventType.START_SERVER, message="other")
    )
    await _until(lambda: service._in_flight_invocations)
    own = asyncio.create_task(
        service.trigger_event(EventType.START_SERVER, message="own")
    )
    await asyncio.sleep(0.01)
    assert not own.done()  # Waiting for the other invocation...

    other_gate.set()
    async with asyncio.timeout(1):  # ... and woken as soon as it finishes.
        await asyncio.gather(own, other)

    assert results == [([EventType.START_SERVER], True)]
    assert _no_leftovers(service)


@pytest.mark.anyio
async def test_deregister_and_wait_waits_for_every_running_invocation():
    service = EventsService()
    gates = {"first": asyncio.Event(), "second": asyncio.Event()}
    entered = []

    async def handler(event: Event) -> None:
        entered.append(event.message)
        await gates[event.message].wait()

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    triggers = [
        asyncio.create_task(service.trigger_event(EventType.START_SERVER, message=name))
        for name in gates
    ]
    await _until(lambda: len(entered) == 2)
    wait = asyncio.create_task(
        service.deregister_event_handler_from_all_event_types_and_wait(handler)
    )

    gates["first"].set()
    await asyncio.sleep(0.01)
    assert not wait.done()  # Woken by the first, still waiting for the second.
    gates["second"].set()

    assert await wait == ([EventType.START_SERVER], True)
    await asyncio.gather(*triggers)
    assert _no_leftovers(service)


@pytest.mark.anyio
async def test_the_deregistered_list_is_filled_in_without_changing_what_is_returned():
    service = EventsService()

    async def handler(event: Event) -> None:
        pass

    service.register_event_handler_to_event_type(EventType.STOP_SERVER, handler)
    deregistered = [EventType.START_SERVER]

    (
        removed,
        drained,
    ) = await service.deregister_event_handler_from_all_event_types_and_wait(
        handler, timeout=None, deregistered=deregistered
    )

    assert (removed, drained) == ([EventType.STOP_SERVER], True)
    assert deregistered == [EventType.START_SERVER, EventType.STOP_SERVER]
