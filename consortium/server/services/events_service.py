import asyncio
import inspect
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from loguru import logger

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks._event import Event
from consortium.framework.framework_types import JSON
from consortium.framework.signal_exceptions import (
    event_hooks_signal_exceptions as event_hook_framework_excs,
)
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    EventHookTriggerError,
)
from consortium.server.exceptions.service_exceptions.events_service_exceptions import (
    EventHandlerAlreadyRegisteredError,
    EventHandlerCancelledError,
    EventHandlerNotRegisteredError,
    InvalidEventTypeError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# TODO: Support creating custom events. <- get a load of this guy i dont know about that lol
class EventsService:
    def __init__(self):
        self._event_handlers = {}
        # Reverse index, `handler -> set[event_type str]`, kept in lockstep with
        # `_event_handlers` by the register/deregister methods below so the two can never
        # diverge. Keys on bound methods (e.g. `hook.on_triggered`, the websocket
        # sender): bound methods hash and compare by `(__func__, __self__)`, so repeated
        # attribute accesses key consistently, but this requires the handler's `__self__`
        # to be hashable, where the old list-scan only ever needed `__eq__`. The key is
        # deleted once its set is empty, otherwise this index would hold a strong
        # reference to every hook and websocket connection that ever registered, for as
        # long as the service lives.
        self._handler_event_types = {}
        # The invocations of each handler that are running, `handler -> {task: depth}`,
        # so a handler can be deregistered and its running invocations waited for
        # (`deregister_event_handler_from_all_event_types_and_wait`). Keyed by task so
        # the wait can leave out the task that asks for it. A handler's key is deleted
        # once nothing of it runs, for the same reason as above.
        self._in_flight_invocations: dict[
            Callable[..., Any], dict[asyncio.Task[Any], int]
        ] = {}
        # Set, and dropped, whenever an invocation of the handler finishes, to wake its
        # waiters.
        self._in_flight_finished: dict[Callable[..., Any], asyncio.Event] = {}
        # The invocations `_cancel_in_flight_invocations` cancelled. They end quietly
        # instead of being reported as failed: the event's sender did nothing wrong.
        # Counted, because a task can be cancelled again before it has finished.
        self._cancelled_invocations: dict[asyncio.Task[Any], int] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self):
        return "Events Service"

    def __repr__(self):
        return "EventsService()"

    @log_and_propagate_error_on_service_method
    def register_event_handler_to_event_type(
        self,
        event_type: EventType,
        event_handler: Callable[[Event], Awaitable[None] | None],
    ) -> None:
        """Registers an event handler for the specified event type.

        Args:
            event_type: The event type to subscribe the handler to.
            event_handler: A callable that accepts an `Event` and is invoked whenever
                the event type is triggered. It may be async or sync. A sync handler
                runs inline on the event loop while it executes, so keep it quick or
                offload blocking work with `asyncio.to_thread`; a slow sync handler
                stalls every other handler and the loop.

        Raises:
            InvalidEventTypeError: If the provided event type does not correspond to a
                valid `EventType` member.
            EventHandlerAlreadyRegisteredError: If the same handler is already
                registered for the given event type.
        """
        try:
            EventType(event_type)
        except ValueError:
            raise InvalidEventTypeError(event_type) from None

        if str(event_type) in self._event_handlers:
            if event_handler in self._event_handlers[str(event_type)]:
                raise EventHandlerAlreadyRegisteredError(event_type=event_type)

        # Index first: it hashes the handler and so is the only step that can fail here.
        # Appending first would leave the two structures diverged on an unhashable
        # handler.
        self._handler_event_types.setdefault(event_handler, set()).add(str(event_type))
        self._event_handlers.setdefault(str(event_type), []).append(event_handler)

    @log_and_propagate_error_on_service_method
    def deregister_event_handler_from_event_type(
        self,
        event_type: EventType,
        event_handler: Callable[[Event], Coroutine[None, None, None]],
    ) -> None:
        """Removes a previously registered event handler from the specified event type.

        Args:
            event_type: The event type to unsubscribe the handler from.
            event_handler: The async callable to remove.

        Raises:
            EventHandlerNotRegisteredError: If the handler is not currently registered
                for the given event type.
        """
        try:
            event_handlers = self._event_handlers[str(event_type)]
        except KeyError:
            raise EventHandlerNotRegisteredError(event_type=event_type) from None

        try:
            # `event_handlers` is passed by reference here.
            event_handlers.remove(event_handler)
        except ValueError:
            raise EventHandlerNotRegisteredError(event_type=event_type) from None

        handler_event_types = self._handler_event_types[event_handler]
        handler_event_types.discard(str(event_type))
        if not handler_event_types:
            del self._handler_event_types[event_handler]

    @log_and_propagate_error_on_service_method
    def get_registered_event_handlers_from_event_type(
        self,
        event_type: EventType,
    ) -> list[Callable[[EventType], Coroutine[None, None, None]]]:
        """Returns all handlers currently registered for the specified event type.

        Args:
            event_type: The event type whose handlers to retrieve.

        Returns:
            A copy of the list of registered handlers, so changing it changes nothing
            here. Empty if no handlers are registered for the event type.
        """
        try:
            return list(self._event_handlers[str(event_type)])
        except KeyError:
            # KeyError being raised implies that no event handlers was registered, so
            # we return an empty list.
            return []

    @log_and_propagate_error_on_service_method
    def get_event_types_from_registered_event_handler(
        self,
        event_handler: Callable[[Event], Coroutine[Any, Any, None]],
    ) -> list[EventType]:
        """Returns all event types that the given handler is currently registered for.

        Args:
            event_handler: The handler to look up.

        Returns:
            A list of event types the handler is subscribed to. Empty if the handler is
            not registered for any event type.
        """
        return [
            EventType(event_type)
            for event_type in self._handler_event_types.get(event_handler, ())
        ]

    @log_and_propagate_error_on_service_method
    def get_all_event_types(self) -> list[EventType]:
        """Returns all supported event types.

        Returns:
            A list of all values from the `EventType` enum.
        """
        return list(EventType)

    @log_and_propagate_error_on_service_method
    def deregister_event_handler_from_all_event_types(
        self,
        event_handler: Callable[[Event], Awaitable[None] | None],
    ) -> list[EventType]:
        """Removes an event handler from every event type it is registered for.

        Driven by what is registered here, not by what the handler's owner declared, so
        subscriptions added or removed at runtime are accounted for.

        Args:
            event_handler: The handler to remove.

        Returns:
            The event types it was removed from. Empty if it was not registered.
        """
        event_types = self.get_event_types_from_registered_event_handler(
            event_handler=event_handler
        )
        for event_type in event_types:
            self.deregister_event_handler_from_event_type(
                event_type=event_type,
                event_handler=event_handler,
            )
        return event_types

    @log_and_propagate_error_on_service_method
    async def deregister_event_handler_from_all_event_types_and_wait(
        self,
        event_handler: Callable[[Event], Awaitable[None] | None],
        timeout: float | None = 5,
        deregistered: list[EventType] | None = None,
    ) -> tuple[list[EventType], bool]:
        """Removes an event handler from every event type, then waits for the
        invocations of it that are running to finish.

        Meant for a caller's own handlers: called on another extension's handler, it
        unsubscribes that extension without telling it, and nothing subscribes it
        again.

        Once it returns with nothing left running, the handler is not running and will
        not be invoked again, including for an event triggered before it was removed
        that has not reached it yet. That is what lets its owner be torn down safely.
        An invocation running in the task that calls this is not waited for: that would
        wait for itself. A running invocation that subscribes the handler again is
        undone once it finishes.

        Args:
            event_handler: The handler to remove.
            timeout: The seconds to wait for the running invocations. Keep it finite:
                `None` waits for as long as they run, forever for a handler that is
                stuck, or that waits, through another task, on the caller.
            deregistered: If given, every event type removed that it does not hold yet
                is also appended to it as it is removed, so a caller that is cancelled
                while this waits still knows what to restore, including types a running
                invocation subscribed the handler to meanwhile.

        Returns:
            The event types it was removed from (to restore them if the caller gives
            up), and whether nothing of it was left running. `False` means `timeout`
            ran out first: it is removed, but still running.
        """
        removed: list[EventType] = []

        def _deregister() -> None:
            for event_type in self.deregister_event_handler_from_all_event_types(
                event_handler=event_handler
            ):
                if event_type not in removed:
                    removed.append(event_type)
                if deregistered is not None and event_type not in deregistered:
                    deregistered.append(event_type)

        _deregister()
        try:
            async with asyncio.timeout(timeout):
                while self._has_other_in_flight_invocations(event_handler):
                    finished = self._in_flight_finished.setdefault(
                        event_handler, asyncio.Event()
                    )
                    await finished.wait()
                    # A finished invocation may have subscribed the handler again.
                    _deregister()
        except TimeoutError:
            _deregister()
            return removed, False
        return removed, True

    @log_and_propagate_error_on_service_method
    async def _cancel_in_flight_invocations(
        self,
        event_handler: Callable[[Event], Awaitable[None] | None],
        timeout: float | None = 5,
        deregistered: list[EventType] | None = None,
    ) -> bool:
        """Deregisters an event handler, cancels its invocations that are running,
        and waits for them to finish.

        Internal to the server, not part of the API extensions use: it is for the
        extension kinds, to escalate a forced unload or a shutdown. An extension that
        could call it could quietly cancel any other extension's handlers.

        What to escalate to once `deregister_event_handler_from_all_event_types_and_wait`
        has given up, so that the handler's owner is not torn down under it. Each
        invocation runs in its own task, the one `trigger_event` starts for it, so only
        those invocations are cancelled. A cancelled invocation ends quietly:
        `trigger_event` does not report it as a failed handler, since the event's
        sender did nothing wrong. An invocation that subscribes the handler again while
        it winds down is undone, and one started meanwhile is cancelled too.

        An invocation running in the task that calls this is left alone. One that
        awaits a trigger which runs the handler again, where the caller is that inner
        invocation, is not: cancelling the outer one cancels the caller with it.

        Args:
            event_handler: The handler whose invocations to cancel.
            timeout: The seconds to wait for them to finish once cancelled. `None` waits
                for as long as they take.
            deregistered: As for
                `deregister_event_handler_from_all_event_types_and_wait`.

        Returns:
            Whether none was left running. `False` means one ignored its cancellation
            for longer than `timeout`.
        """

        def _deregister() -> None:
            for event_type in self.deregister_event_handler_from_all_event_types(
                event_handler=event_handler
            ):
                if deregistered is not None and event_type not in deregistered:
                    deregistered.append(event_type)

        current_task = asyncio.current_task()
        # Cancelled by this call, so none is cancelled twice by it.
        cancelled: set[asyncio.Task[Any]] = set()

        def _cancel_new() -> list[asyncio.Task[Any]]:
            tasks = [
                task
                for task in self._in_flight_invocations.get(event_handler, ())
                if task is not current_task
            ]
            for task in tasks:
                if task not in cancelled:
                    cancelled.add(task)
                    if task.cancel():
                        self._cancelled_invocations[task] = (
                            self._cancelled_invocations.get(task, 0) + 1
                        )
            return tasks

        try:
            async with asyncio.timeout(timeout):
                while True:
                    _deregister()
                    tasks = _cancel_new()
                    if not tasks:
                        return True
                    # Woken by each that finishes, not only the last: one may have
                    # subscribed the handler again while another still runs.
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except TimeoutError:
            _deregister()
            _cancel_new()
            return False

    def _has_other_in_flight_invocations(
        self, event_handler: Callable[..., Any]
    ) -> bool:
        tasks = self._in_flight_invocations.get(event_handler)
        if not tasks:
            return False
        current_task = asyncio.current_task()
        return any(task is not current_task for task in tasks)

    async def _invoke_event_handler(
        self,
        event_type: EventType,
        event_handler: Callable[[Event], Awaitable[None] | None],
        event: Event,
    ) -> None:
        # Call the handler inside a coroutine so both sync and async handlers can be
        # gathered uniformly: a sync handler's return (or raise) is captured by the
        # gather rather than escaping while the argument tuple is being built.
        #
        # `trigger_event` snapshots the handlers before `gather` starts this a tick
        # later, so a handler deregistered in between must not run: check again here.
        # Nothing is awaited between the check and recording the invocation as running,
        # so a deregister-and-wait either stops it here or waits for it to finish.
        if str(event_type) not in self._handler_event_types.get(event_handler, ()):
            return
        current_task = asyncio.current_task()
        assert current_task is not None
        tasks = self._in_flight_invocations.setdefault(event_handler, {})
        tasks[current_task] = tasks.get(current_task, 0) + 1
        try:
            result = event_handler(event)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError as exc:
            # Cancelled by `_cancel_in_flight_invocations`, and by nothing else (the
            # caller of `trigger_event` being cancelled too, say): end quietly.
            ours = self._cancelled_invocations.pop(current_task, 0)
            remaining = current_task.cancelling()
            for _ in range(ours):
                remaining = current_task.uncancel()
            if ours and remaining == 0:
                return
            if remaining == 0:
                # Nothing cancelled this task: the handler ended with a
                # `CancelledError` of its own (it awaited something cancelled under
                # it, say). Reported as an ordinary error, raised here so that it keeps
                # the handler's traceback and the cancellation's message: let out of
                # the task, the `CancelledError` would cancel it, and `gather` would
                # hand back a bare new one.
                raise EventHandlerCancelledError(
                    event_type=event_type,
                    event_handler_str=_event_handler_str(event_handler),
                ) from exc
            # This task was cancelled (with the sender, or on its own): let it be.
            raise
        finally:
            self._cancelled_invocations.pop(current_task, None)
            depth = tasks[current_task] - 1
            if depth:
                tasks[current_task] = depth
            else:
                del tasks[current_task]
                if not tasks:
                    del self._in_flight_invocations[event_handler]
                # Woken whenever any invocation finishes, not only the last: a waiter
                # that is itself an invocation of the handler waits only for the others.
                finished = self._in_flight_finished.pop(event_handler, None)
                if finished is not None:
                    finished.set()

    @log_and_propagate_error_on_service_method
    async def trigger_event(
        self, event_type: EventType, message: str = "", data: JSON | None = None
    ) -> None:
        """Triggers an event, invoking all handlers registered for the given event type.

        Handlers run concurrently. A handler that fails or is cancelled does not affect
        the others (one the server cancelled to tear its event hook down is not
        reported at all): every failure is collected and re-raised together as an
        `ExceptionGroup` once all handlers have finished. A handler that ends with
        `asyncio.CancelledError` is reported as an `EventHandlerCancelledError` (the
        `CancelledError` is its `__cause__`), not as a `CancelledError`, which an
        `ExceptionGroup` cannot hold and which would read as the sender's own
        cancellation. Event hooks that raise
        `EventHookTriggerError` (the framework-level signal from
        `consortium.framework.signal_exceptions.event_hooks_signal_exceptions`) from
        `on_triggered()` have that error remapped to the consortium-level
        `EventHookTriggerError`, preserving the original `message` and `detail`.

        Because handlers run concurrently, and because separate triggers are dispatched
        as independent tasks, a handler may be entered again before an earlier call has
        returned. Handlers that mutate shared state across an `await` must guard it, and
        no ordering is guaranteed between handlers or between triggers.

        Args:
            event_type: The type of event to trigger.
            message: A human-readable description of the event.
            data: Structured data payload associated with the event. Defaults to an
                empty dict when `None`.

        Raises:
            ExceptionGroup: If one or more handlers fail. May contain the
                consortium-level `EventHookTriggerError` (remapped from the
                framework-level signal raised by a handler's `on_triggered()`),
                `EventHandlerCancelledError` for a handler that was cancelled, and any
                other exception a handler raised.
            asyncio.CancelledError: If the caller awaiting this method is itself
                cancelled, in which case the pending handlers are cancelled too.
        """
        if str(event_type) not in self._event_handlers:
            return
        if data is None:
            data = {}

        event = Event(
            event_type=event_type,
            message=message,
            data=data,
        )
        # Snapshotted because a handler can deregister itself from another task while
        # this one is suspended: iterating the live list would shift it mid-trigger and
        # silently skip a handler. Websocket senders do exactly this on disconnect.
        event_handlers = list(self._event_handlers[str(event.event_type)])
        # `return_exceptions=True` is what makes a failing or cancelled handler local to
        # itself. A `CancelledError` raised by a handler comes back as a result, so the
        # siblings are untouched and the already-collected failures survive to be
        # raised. Cancellation aimed at *this* coroutine still cancels the gather and
        # propagates, which is the distinction `TaskGroup` cannot express here since it
        # tears down the siblings on the first failure.
        results = await asyncio.gather(
            *(
                self._invoke_event_handler(event.event_type, event_handler, event)
                for event_handler in event_handlers
            ),
            return_exceptions=True,
        )

        errors = []
        for event_handler, result in zip(event_handlers, results, strict=True):
            # Deliberately wider than `Exception`: `CancelledError` is a `BaseException`
            # and is the case this collection exists to catch.
            if not isinstance(result, BaseException):
                continue
            if isinstance(result, (KeyboardInterrupt, SystemExit)):
                raise result
            if isinstance(result, asyncio.CancelledError):
                # A handler's task cancelled on its own, not with this trigger (which
                # would have raised from the `gather`). The handler's own
                # `CancelledError` was already reported from inside its task, with its
                # traceback; this one is all `gather` keeps of the task.
                cancelled = EventHandlerCancelledError(
                    event_type=event.event_type,
                    event_handler_str=_event_handler_str(event_handler),
                )
                cancelled.__cause__ = result
                errors.append(cancelled)
                continue
            if not isinstance(result, Exception):
                # Any other `BaseException` cannot be grouped either, and is not
                # meant to be caught: let it through as is.
                raise result
            if isinstance(result, event_hook_framework_excs.EventHookTriggerError):
                errors.append(
                    EventHookTriggerError(
                        event_hook_str=_event_handler_str(event_handler),
                        error_message=result.message,
                        detail=result.detail,
                    )
                )
            else:
                errors.append(result)

        if errors:
            raise ExceptionGroup(
                f"{len(errors)} event handler(s) failed for {event.event_type!r}",
                errors,
            )


# What a handler is called in errors: the event hook (or other object) a bound method
# belongs to, or the function itself.
def _event_handler_str(event_handler: Callable[..., Any]) -> str:
    return str(getattr(event_handler, "__self__", event_handler))
