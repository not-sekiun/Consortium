import asyncio
from collections.abc import Awaitable
from typing import Any


# Awaits `operation` to completion even if the caller is cancelled meanwhile, then
# re-raises the cancellation, so a close or logout is never abandoned half done.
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
