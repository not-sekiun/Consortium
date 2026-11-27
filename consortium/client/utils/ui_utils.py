import asyncio
import math
from contextlib import suppress
from functools import wraps

from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout
from rich.live import Live
from rich.spinner import Spinner

from consortium.client.utils.printer_utils import console


async def confirm_yes_no(prompt: str) -> bool:
    # Let CancelledError propagate so task or session cancellation is not swallowed.
    try:
        with patch_stdout(raw=True):
            response = await PromptSession().prompt_async(message=prompt)
    except KeyboardInterrupt, EOFError:
        return False
    return response.strip().lower() in ("y", "yes")


# Currently only used for client session connection related functions.
def with_spinner(
    text: str = "Connecting to server...",
    timeout: float | None = None,
):
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            if timeout is None:
                spinner = Spinner("dots", text=text)
                with Live(
                    spinner, refresh_per_second=10, transient=True, console=console
                ):
                    return await func(*args, **kwargs)

            initial_remaining = max(0, math.ceil(timeout))
            spinner = Spinner("dots", text=f"{text} ({initial_remaining}s)")

            async def countdown(live: Live) -> None:
                for remaining in range(initial_remaining, 0, -1):
                    spinner.update(text=f"{text} ({remaining}s)")
                    live.update(spinner)
                    await asyncio.sleep(1)

            with Live(
                spinner, refresh_per_second=10, transient=True, console=console
            ) as live:
                countdown_task = asyncio.create_task(countdown(live))
                try:
                    async with asyncio.timeout(timeout):
                        return await func(*args, **kwargs)
                finally:
                    countdown_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await countdown_task

        return wrapper

    return decorator
