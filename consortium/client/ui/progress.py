import asyncio
import math
from contextlib import suppress
from functools import wraps

from rich.live import Live
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.spinner import Spinner
from rich.text import Text

from consortium.client.ui.console import console

_PROGRESS_LINE_LENGTH = 10


# A line, heavy as far as the work got, and the number of completed steps.
def create_progress_line(color: str, completed: int, total: int) -> Text:
    filled = _PROGRESS_LINE_LENGTH * completed // total if total else 0
    return Text.assemble(
        (console.symbols.heavy_line * filled, f"bold {color}"),
        (console.symbols.line * (_PROGRESS_LINE_LENGTH - filled), "dim"),
        f" {completed}/{total}",
    )


# Shared by the operations on repository resources so that the phases of a single command
# (archiving a directory, then uploading it) are rendered identically. The spinner is what
# distinguishes work that is still running from a display that has stalled, which matters
# for the phases whose progress cannot be measured: the walk of a directory before its
# total size is known, and the wait for the server's response after the last byte of an
# upload has been sent.
def create_transfer_progress() -> Progress:
    return Progress(
        SpinnerColumn(console.symbols.spinner),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=True,
    )


# Currently only used for client session connection related functions.
def with_spinner(
    text: str = "Connecting to server...",
    timeout: float | None = None,
):
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            if timeout is None:
                spinner = Spinner(console.symbols.spinner, text=text)
                with Live(
                    spinner, refresh_per_second=10, transient=True, console=console
                ):
                    return await func(*args, **kwargs)

            initial_remaining = max(0, math.ceil(timeout))
            spinner = Spinner(
                console.symbols.spinner, text=f"{text} ({initial_remaining}s)"
            )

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
