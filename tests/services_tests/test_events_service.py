import asyncio
import traceback

import pytest

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks._event import Event
from consortium.server.exceptions.service_exceptions.events_service_exceptions import (
    EventHandlerAlreadyRegisteredError,
    EventHandlerCancelledError,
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


# Every handler receives the same event.
@pytest.mark.anyio
async def test_a_handler_changing_a_serialized_event_does_not_change_the_event():
    service = EventsService()
    received = []

    def changing_handler(event: Event) -> None:
        event.to_json()["data"]["hosts"].append("b")

    service.register_event_handler_to_event_type(
        EventType.START_SERVER, changing_handler
    )
    service.register_event_handler_to_event_type(
        EventType.START_SERVER, received.append
    )

    await service.trigger_event(EventType.START_SERVER, data={"hosts": ["a"]})

    assert received[0].data == {"hosts": ["a"]}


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


# A handler can end with `CancelledError` without the server cancelling it, by
# awaiting something cancelled under it. It is reported like any other failure, as an
# `Exception` (an `ExceptionGroup` cannot hold a `CancelledError`), and the other
# handlers' failures are reported with it.
@pytest.mark.anyio
async def test_a_handler_cancelled_under_it_is_reported_with_the_other_failures():
    service = EventsService()
    received = []

    async def cancelled_handler(event: Event) -> None:
        future = asyncio.get_running_loop().create_future()
        future.cancel()
        await future

    def failing_handler(event: Event) -> None:
        raise ValueError("boom")

    def sibling_handler(event: Event) -> None:
        received.append(event)

    for handler in (cancelled_handler, failing_handler, sibling_handler):
        service.register_event_handler_to_event_type(EventType.START_SERVER, handler)

    with pytest.raises(ExceptionGroup) as exc_info:
        async with asyncio.timeout(2):
            await service.trigger_event(EventType.START_SERVER)

    assert len(received) == 1
    errors = exc_info.value.exceptions
    assert len(errors) == 2
    cancelled = next(e for e in errors if isinstance(e, EventHandlerCancelledError))
    assert isinstance(cancelled.__cause__, asyncio.CancelledError)
    assert cancelled.detail == {
        "event_type": str(EventType.START_SERVER),
        "event_handler": str(cancelled_handler),
    }
    assert any(isinstance(error, ValueError) for error in errors)


# What a sender does with a failed trigger (log it and go on, as the server's shutdown
# does for `STOP_SERVER`) must still work when a handler was cancelled.
@pytest.mark.anyio
async def test_a_cancelled_handler_is_caught_as_an_ordinary_exception():
    service = EventsService()

    async def cancelled_handler(event: Event) -> None:
        raise asyncio.CancelledError

    service.register_event_handler_to_event_type(
        EventType.START_SERVER, cancelled_handler
    )

    caught = None
    try:
        async with asyncio.timeout(2):
            await service.trigger_event(EventType.START_SERVER)
    except Exception as exc:
        caught = exc
    assert isinstance(caught, ExceptionGroup)
    assert [type(error) for error in caught.exceptions] == [EventHandlerCancelledError]
    # The sender's task is not left looking cancelled.
    assert asyncio.current_task().cancelling() == 0


# The report keeps where in the handler it was cancelled, and the cancellation's
# message, and names an event hook by the hook its handler belongs to.
@pytest.mark.anyio
async def test_a_cancelled_handler_keeps_its_traceback_and_message():
    service = EventsService()

    class _Hook:
        def __str__(self) -> str:
            return "the-hook"

        async def _inner_helper(self) -> None:
            future = asyncio.get_running_loop().create_future()
            future.cancel("upstream cancelled")
            await future

        async def on_triggered(self, event: Event) -> None:
            await self._inner_helper()

    hook = _Hook()
    service.register_event_handler_to_event_type(
        EventType.START_SERVER, hook.on_triggered
    )

    with pytest.raises(ExceptionGroup) as exc_info:
        async with asyncio.timeout(2):
            await service.trigger_event(EventType.START_SERVER)

    [cancelled] = exc_info.value.exceptions
    assert isinstance(cancelled, EventHandlerCancelledError)
    assert cancelled.detail["event_handler"] == "the-hook"
    cause = cancelled.__cause__
    assert isinstance(cause, asyncio.CancelledError)
    assert cause.args == ("upstream cancelled",)
    frames = traceback.extract_tb(cause.__traceback__)
    assert any(frame.name == "_inner_helper" for frame in frames)


# A handler's task cancelled on its own (not with the trigger) is reported too.
@pytest.mark.anyio
async def test_a_handler_task_cancelled_on_its_own_is_reported():
    service = EventsService()
    entered = asyncio.Event()

    async def handler(event: Event) -> None:
        entered.set()
        await asyncio.Event().wait()

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
        [handler_task] = service._in_flight_invocations[handler]
        handler_task.cancel()
        with pytest.raises(ExceptionGroup) as exc_info:
            async with asyncio.timeout(2):
                await trigger
    finally:
        trigger.cancel()
        await asyncio.gather(trigger, return_exceptions=True)
    [cancelled] = exc_info.value.exceptions
    assert isinstance(cancelled, EventHandlerCancelledError)
    assert isinstance(cancelled.__cause__, asyncio.CancelledError)


# Any other `BaseException` cannot be grouped, and is not meant to be caught: it is
# let through as is, not turned into a TypeError.
@pytest.mark.anyio
async def test_another_base_exception_from_a_handler_is_raised_as_is():
    class _CustomBase(BaseException):
        pass

    service = EventsService()

    async def handler(event: Event) -> None:
        raise _CustomBase("fatal")

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    with pytest.raises(_CustomBase, match="fatal"):
        async with asyncio.timeout(2):
            await service.trigger_event(EventType.START_SERVER)


# The sender's own cancellation reaches it as a cancellation, whatever the handlers
# ended with: it is never wrapped or grouped.
@pytest.mark.anyio
async def test_a_cancelled_sender_gets_a_cancelled_error_not_a_group():
    service = EventsService()
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def cancelled_handler(event: Event) -> None:
        raise asyncio.CancelledError

    async def slow_handler(event: Event) -> None:
        entered.set()
        await gate.wait()

    service.register_event_handler_to_event_type(
        EventType.START_SERVER, cancelled_handler
    )
    service.register_event_handler_to_event_type(EventType.START_SERVER, slow_handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
        trigger.cancel()
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(2):
                await trigger
    finally:
        gate.set()
        await asyncio.gather(trigger, return_exceptions=True)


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


def test_changing_the_returned_handler_list_changes_no_registration():
    service = EventsService()

    async def handler(event: Event) -> None:
        pass

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    service.get_registered_event_handlers_from_event_type(
        EventType.START_SERVER
    ).clear()

    assert service.get_registered_event_handlers_from_event_type(
        EventType.START_SERVER
    ) == [handler]
    assert service.get_event_types_from_registered_event_handler(handler) == [
        EventType.START_SERVER
    ]
    assert service.deregister_event_handler_from_all_event_types(handler) == [
        EventType.START_SERVER
    ]
    assert (
        service.get_registered_event_handlers_from_event_type(EventType.START_SERVER)
        == []
    )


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
    try:
        await asyncio.sleep(0.01)
        assert not wait.done()
        # Deregistered already: a trigger while it waits does not reach the handler.
        await service.trigger_event(EventType.STOP_SERVER)
        assert entered == [EventType.START_SERVER]

        gate.set()
        async with asyncio.timeout(2):
            removed, drained = await wait
            await trigger
    finally:
        gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(wait, trigger, return_exceptions=True)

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
    try:
        async with asyncio.timeout(2):
            (
                removed,
                drained,
            ) = await service.deregister_event_handler_from_all_event_types_and_wait(
                handler, timeout=0.01
            )

        # Returned, not raised: nothing is logged as an unhandled error.
        assert (removed, drained) == ([EventType.START_SERVER], False)
        assert service.get_event_types_from_registered_event_handler(handler) == []
    finally:
        gate.set()
        async with asyncio.timeout(2):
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
    try:
        await asyncio.sleep(0)
        gate.set()
        async with asyncio.timeout(2):
            removed, drained = await wait
            await trigger
    finally:
        gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(wait, trigger, return_exceptions=True)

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
    try:
        await asyncio.sleep(0.01)
        assert not own.done()  # Waiting for the other invocation...

        other_gate.set()
        async with asyncio.timeout(1):  # ... and woken as soon as it finishes.
            await asyncio.gather(own, other)
    finally:
        other_gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(own, other, return_exceptions=True)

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
    try:
        gates["first"].set()
        await asyncio.sleep(0.01)
        assert not wait.done()  # Woken by the first, still waiting for the second.
        gates["second"].set()

        async with asyncio.timeout(2):
            assert await wait == ([EventType.START_SERVER], True)
            await asyncio.gather(*triggers)
    finally:
        for gate in gates.values():
            gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(wait, *triggers, return_exceptions=True)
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


@pytest.mark.anyio
async def test_cancelled_invocations_end_quietly_and_the_caller_is_left_alone():
    service = EventsService()
    gate = asyncio.Event()
    calls = []

    async def handler(event: Event) -> None:
        if event.message == "caller":
            calls.append(await service._cancel_in_flight_invocations(handler))
            calls.append("caller finished")
            return
        calls.append("entered")
        try:
            await gate.wait()
        except asyncio.CancelledError:
            calls.append("cancelled")
            raise

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    other = asyncio.create_task(
        service.trigger_event(EventType.START_SERVER, message="other")
    )
    await _until(lambda: calls == ["entered"])
    try:
        async with asyncio.timeout(2):
            # Run from an invocation of the handler itself: it cancels only the other one.
            await service.trigger_event(EventType.START_SERVER, message="caller")
            # The cancelled invocation is not reported as a failed handler.
            await other
    finally:
        gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(other, return_exceptions=True)

    assert calls == ["entered", "cancelled", True, "caller finished"]
    assert _no_leftovers(service)
    assert not service._cancelled_invocations


@pytest.mark.anyio
async def test_cancel_in_flight_invocations_reports_one_that_ignores_cancellation():
    service = EventsService()
    gate = asyncio.Event()
    calls = []

    async def handler(event: Event) -> None:
        calls.append("entered")
        try:
            await gate.wait()
        except asyncio.CancelledError:
            # Ignores the first cancellation only, so a failing test cannot hang.
            calls.append("ignored cancel")
            await gate.wait()

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    await _until(lambda: calls)
    try:
        async with asyncio.timeout(2):
            finished = await service._cancel_in_flight_invocations(
                handler, timeout=0.01
            )
    finally:
        gate.set()
        async with asyncio.timeout(2):
            await trigger

    assert finished is False
    assert calls == ["entered", "ignored cancel"]
    assert _no_leftovers(service)
    assert not service._cancelled_invocations


@pytest.mark.anyio
async def test_an_invocation_cancelled_twice_still_ends_quietly():
    service = EventsService()
    gate = asyncio.Event()
    calls = []

    async def handler(event: Event) -> None:
        calls.append("entered")
        try:
            await gate.wait()
        except asyncio.CancelledError:
            # Winds down slowly, so it is cancelled again before it has finished.
            calls.append("winding down")
            await gate.wait()

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    trigger = asyncio.create_task(service.trigger_event(EventType.START_SERVER))
    await _until(lambda: calls)
    try:
        async with asyncio.timeout(2):
            first = await service._cancel_in_flight_invocations(handler, timeout=0.01)
            second = await service._cancel_in_flight_invocations(handler, timeout=1)
        # Not reported as a failed handler: the server cancelled it.
        async with asyncio.timeout(1):
            await trigger
    finally:
        gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(trigger, return_exceptions=True)
    assert (first, second) == (False, True)
    assert not service._cancelled_invocations


@pytest.mark.anyio
async def test_cancelling_undoes_a_resubscription_at_once_while_another_invocation_runs():
    service = EventsService()
    release = asyncio.Event()
    calls = []

    async def handler(event: Event) -> None:
        name = event.message
        calls.append(f"{name} entered")
        try:
            await release.wait()
        except asyncio.CancelledError:
            if name == "stubborn":
                calls.append("stubborn ignored cancel")
                await release.wait()
                return
            service.register_event_handler_to_event_type(EventType.STOP_SERVER, handler)
            calls.append("resubscriber subscribed again")
            raise

    service.register_event_handler_to_event_type(EventType.START_SERVER, handler)
    triggers = [
        asyncio.create_task(service.trigger_event(EventType.START_SERVER, message=name))
        for name in ("stubborn", "resubscriber")
    ]
    await _until(lambda: len(calls) == 2)
    cancel = asyncio.create_task(
        service._cancel_in_flight_invocations(handler, timeout=0.2)
    )
    try:
        await _until(lambda: "resubscriber subscribed again" in calls)
        await asyncio.sleep(0.01)
        # The stubborn invocation still runs, yet the new subscription is gone already.
        assert not cancel.done()
        assert service.get_event_types_from_registered_event_handler(handler) == []
        await service.trigger_event(EventType.STOP_SERVER, message="late")
        assert "late entered" not in calls
        async with asyncio.timeout(2):
            assert await cancel is False
    finally:
        release.set()
        cancel.cancel()
        async with asyncio.timeout(2):
            await asyncio.gather(cancel, *triggers, return_exceptions=True)
    assert not service._cancelled_invocations
