import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def complete_cleanup(operation: Awaitable[Any]) -> Any:
    async def capture_result():
        try:
            return True, await operation
        except BaseException as exc:
            return False, exc

    task = asyncio.create_task(capture_result())
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancelled = exc
    succeeded, result = task.result()
    if cancelled is not None:
        if not succeeded:
            cancelled.add_note(f"Cleanup ended with {type(result).__name__}: {result}")
        raise cancelled
    if not succeeded:
        raise result
    return result


# Every step runs even if earlier ones fail, so one failure cannot leak the rest. An
# interrupt (e.g. cancellation) still propagates once all steps have had their turn.
async def run_cleanup_steps(*steps: Callable[[], Awaitable[Any]]) -> None:
    errors: list[Exception] = []
    interrupt: BaseException | None = None
    for step in steps:
        try:
            await step()
        except Exception as exc:
            errors.append(exc)
        except BaseException as exc:
            interrupt = interrupt or exc
    if interrupt is not None:
        for error in errors:
            interrupt.add_note(
                f"Cleanup also failed with {type(error).__name__}: {error}"
            )
        raise interrupt
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup("Multiple cleanup steps failed.", errors)
