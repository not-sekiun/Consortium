import asyncio
from collections.abc import (
    Coroutine,
    Set as AbstractSet,
)
from typing import Any

from loguru import logger
from pydantic import JsonValue

from consortium.framework._core.logger_type import LoggerType
from consortium.server.utils.error_utils import is_domain_error

# How long a coroutine that `run_with_time_limit` cancels can take to end.
_CANCEL_TIMEOUT_SECONDS = 10.0

_background_tasks = set()

_background_task_logger = logger.bind(
    logger_name="Background Task", logger_type=LoggerType.SERVER_LOGGER
)


def _log_background_task_error(task: asyncio.Task) -> None:
    # Fire and forget tasks have no caller left to propagate to, so this is the only
    # place their failures can be reported. Calling `task.exception()` is also what marks
    # the exception as retrieved: without it asyncio reports the failure itself as
    # "Task exception was never retrieved", at an arbitrary later point during garbage
    # collection and outside the server's own logging.
    if task.cancelled():
        return
    exception = task.exception()
    if exception is None:
        return

    # Mirrors `log_and_propagate_error_on_service_method`: an anticipated framework error
    # is an ordinary error, anything else is an exception nobody accounted for and is
    # logged with its traceback so it can be tracked down.
    if is_domain_error(exception):
        _background_task_logger.error(
            "Error in background task `{}`. {}: {}",
            task.get_name(),
            type(exception).__name__,
            exception,
        )
    else:
        _background_task_logger.opt(colors=True, exception=exception).critical(
            "<white><RED><bold>Unhandled exception in background task `{}`. {}: {}</></></>",
            task.get_name(),
            type(exception).__name__,
            exception,
        )


# Running fire and forget background tasks safely. The _coroutine set is needed since
# tasks are only held onto by a weak reference and may be GCed at any time.
#
# `asyncio.create_task` requires a running event loop, so every caller must already be
# running inside one. Calling a service method that schedules an event from outside the
# loop raises `RuntimeError`. That is a programming error rather than a domain condition
# and no caller can act on it, so it is documented here at its origin instead of in the
# `Raises:` block of every service method that happens to emit an event.
#
# Returns the task for a caller that may have to wait for it or cancel it.
def run_async_background_task(coroutine: Coroutine) -> asyncio.Task:
    # The task is named after the coroutine so a failure can be traced back to what was
    # launched, rather than to asyncio's positional `Task-<n>` default.
    task = asyncio.create_task(coroutine, name=getattr(coroutine, "__qualname__", None))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    task.add_done_callback(_log_background_task_error)
    return task


async def wait_for_background_tasks(
    timeout: float,
    ignore: AbstractSet[asyncio.Task] = frozenset(),
) -> set[asyncio.Task]:
    """Waits for the scheduled background tasks to finish, including any they schedule.

    Args:
        timeout: The most seconds to wait in total.
        ignore: Tasks not to wait for.

    Returns:
        The tasks still running when the timeout ran out, which keep running. Empty if
            every task finished.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    # The caller may itself be a background task, which cannot wait for itself.
    current_task = asyncio.current_task()
    # A task can schedule more tasks (an event handler that emits another event), so
    # look again after each wait until nothing is left.
    while pending := {
        task
        for task in _background_tasks
        if task is not current_task and task not in ignore
    }:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return pending
        _, still_running = await asyncio.wait(pending, timeout=remaining)
        # With the default `ALL_COMPLETED`, tasks are left only if the timeout ran out.
        if still_running:
            return still_running
    return set()


# What `run_with_time_limit` ran was given up on, or was cancelled by its own code.
class TaskInterruptedError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
        self.detail: dict[str, JsonValue] = {}


# Runs what an extension can hold up (its hook, or a stop or an event that calls hooks) in
# a task of its own, so that it cannot hold up the server: one that takes longer than
# `timeout` is cancelled, and left behind if it does not end then. Whatever it had begun
# is then left as it is, such as a runnable that is still STOPPING. It also tells a
# `CancelledError` of its own (it awaited a task that it had cancelled) from a
# cancellation of the server.
async def run_with_time_limit(
    coroutine: Coroutine[Any, Any, None], timeout: float
) -> None:
    task = asyncio.create_task(coroutine)
    try:
        await asyncio.wait({task}, timeout=timeout)
    finally:
        # Also when the caller is cancelled.
        in_time = task.done()
        if not in_time:
            task.cancel()
            await asyncio.wait({task}, timeout=_CANCEL_TIMEOUT_SECONDS)
    if not in_time:
        message = f"It did not finish within {timeout:g} seconds and was cancelled."
        if not task.done():
            message += (
                f" It was still running {_CANCEL_TIMEOUT_SECONDS:g} seconds later."
            )
        raise TaskInterruptedError(message)
    if task.cancelled():
        raise TaskInterruptedError("A task that it was waiting for was cancelled.")
    task.result()
