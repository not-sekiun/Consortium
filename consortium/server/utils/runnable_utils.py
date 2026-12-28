import asyncio

from consortium.framework._core.runnables import RunnableLifeCycle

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
