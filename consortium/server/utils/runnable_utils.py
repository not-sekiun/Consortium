import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from consortium.api.models.enums import State
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.server.utils.background_task_utils import (
    TaskInterruptedError,
    run_with_time_limit,
)

if TYPE_CHECKING:
    from loguru import Logger

# How long an operator waits for a runnable to start, to stop or to end once cancelled.
TRANSITION_TIMEOUT_SECONDS = 30.0


# These run in the task of the caller, not in one of their own like `run_with_time_limit`:
# a runnable tells by the task that one of its own hooks called, which must not wait for
# the run that it is part of.


# A runnable whose `on_started` does not return in time is INITIALIZED again afterwards.
async def start_within_time_limit(
    runnable: RunnableLifeCycle, blocking: bool, timeout: float | None
) -> None:
    try:
        async with asyncio.timeout(timeout):
            await runnable.start()
            if blocking:
                await runnable.wait_until_started()
    except TimeoutError:
        error_message = f"It did not start within {timeout:g} seconds."
        if runnable._is_in_use():
            # The start never began: it waited for the last run to end.
            error_message += " Its last run is still going: cancel it first."
        raise runnable._runnable_life_cycle_exceptions.start(
            runnable_str=str(runnable), error_message=error_message, detail={}
        ) from None


# A runnable whose `on_stopped` does not return in time is RUNNING again afterwards, and one
# whose run does not end (which only `blocking` waits for) STOPPED. Both can be cancelled.
async def stop_within_time_limit(
    runnable: RunnableLifeCycle, blocking: bool, timeout: float
) -> None:
    try:
        async with asyncio.timeout(timeout):
            await runnable.stop()
            if blocking:
                await runnable.wait_until_stopped()
    except TimeoutError:
        raise runnable._runnable_life_cycle_exceptions.stop(
            runnable_str=str(runnable),
            error_message=(
                f"It did not stop within {timeout:g} seconds. "
                f"Cancel it to end it without waiting."
            ),
            detail={},
        ) from None


# A runnable whose run ignores the cancellation settles on CANCELLED if it ends later.
async def cancel_within_time_limit(
    runnable: RunnableLifeCycle, blocking: bool, timeout: float
) -> None:
    try:
        async with asyncio.timeout(timeout):
            await runnable.cancel()
            if blocking:
                await runnable.wait_until_stopped()
    except TimeoutError:
        raise runnable._runnable_life_cycle_exceptions.stop(
            runnable_str=str(runnable),
            error_message=(
                f"It was cancelled, but did not end within {timeout:g} seconds."
            ),
            detail={},
        ) from None


# A runnable that is still starting (its `on_started` is running, or its run loop has not
# reached RUNNING yet) cannot be stopped. Waits for the start to finish, and returns whether
# it is still starting when the wait gives up.
async def wait_for_pending_start(
    runnable: RunnableLifeCycle, timeout: float | None
) -> bool:
    if runnable.status.state is not State.STARTED:
        return False
    try:
        async with asyncio.timeout(timeout):
            await runnable.wait_until_started()
    except TimeoutError:
        return True
    return False


# Returns whether the start ended.
async def cancel_pending_start(
    runnable: RunnableLifeCycle, timeout: float | None
) -> bool:
    try:
        async with asyncio.timeout(timeout):
            await runnable._cancel_pending_start()
    except TimeoutError:
        return False
    return True


# Stops a runnable for shutdown. One that refuses to stop or does not stop in time is
# cancelled, so that it does not go on while the extensions it uses are torn down. `stop` and
# `cancel` are passed in because a service also announces them. Never raises an `Exception`:
# what goes wrong is logged.
async def stop_or_cancel(
    runnable: RunnableLifeCycle,
    stop: Callable[[], Awaitable[object]],
    cancel: Callable[[], Awaitable[object]],
    start_timeout: float,
    stop_timeout: float,
    logger: Logger,
) -> None:
    if await wait_for_pending_start(runnable=runnable, timeout=start_timeout):
        if await cancel_pending_start(runnable=runnable, timeout=start_timeout):
            logger.warning(
                "  - {} was still starting after {} seconds and its start was cancelled.",
                runnable,
                start_timeout,
            )
        else:
            logger.error(
                "  - {} was still starting {} seconds after its start was cancelled.",
                runnable,
                start_timeout,
            )
    # One stopped just before shutdown can still be finishing its run.
    if runnable.status.state != State.RUNNING and runnable._runtime_loop_task is None:
        logger.info("  - {} is not running, skipped stop procedure.", runnable)
        return

    async def stop_and_wait() -> None:
        if runnable.status.state == State.RUNNING:
            await stop()
        await runnable.wait_until_stopped()

    async def cancel_and_wait() -> None:
        if runnable.status.state == State.RUNNING:
            # Its stop timed out in, or was refused by, `on_stopped`.
            await cancel()
            logger.warning("  - Cancelled: {}.", runnable)
        elif (
            runnable.status.state == State.STOPPING
            and runnable._runtime_loop_task is not None
        ):
            # Its `on_stopped` ignored its cancellation, so its stop never ends and holds
            # the lock that `cancel` needs.
            runnable._runtime_loop_task.cancel()
            await runnable.wait_until_stopped()
            logger.warning(
                "  - Cancelled the run of {}, whose stop did not end.", runnable
            )
        elif await runnable._cancel_run_still_draining():
            # Its stop was committed, or went FATAL, but its run went on.
            logger.warning(
                "  - Cancelled the run of {}, which went on after it was stopped.",
                runnable,
            )

    try:
        await run_with_time_limit(coroutine=stop_and_wait(), timeout=stop_timeout)
        logger.success("  - Stopped: {}.", runnable)
        return
    except TaskInterruptedError:
        logger.warning("  - {} did not stop within {} seconds.", runnable, stop_timeout)
    except Exception as exc:
        logger.error("  - Failed to stop {} due to error: {}", runnable, exc)
    try:
        await run_with_time_limit(coroutine=cancel_and_wait(), timeout=stop_timeout)
    except TaskInterruptedError:
        logger.error(
            "  - {} was still running {} seconds after it was cancelled.",
            runnable,
            stop_timeout,
        )
    except Exception as exc:
        logger.error("  - Failed to cancel {} due to error: {}", runnable, exc)
