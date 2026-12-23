import asyncio
from collections.abc import Awaitable, Callable

from consortium.api.models.enums import EventType
from consortium.server.server import Server
from consortium.server.server_services import ServerServices


# Runs a server for real, on its configured port: starts it, calls `while_serving` once it
# has announced its start, then stops it as an interrupt does. A startup failure is raised.
async def run_server(
    server: Server,
    services: ServerServices,
    while_serving: Callable[[], Awaitable[None]] | None = None,
) -> None:
    started = asyncio.Event()
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=lambda event: started.set()
    )
    running = asyncio.create_task(server.start_server())
    announced = asyncio.create_task(started.wait())
    try:
        await asyncio.wait({running, announced}, return_when=asyncio.FIRST_COMPLETED)
        if started.is_set() and while_serving is not None:
            await while_serving()
    finally:
        announced.cancel()
        running.cancel()
        # Not `await running`: a caller's timeout must not pass for the server's own end.
        await asyncio.wait({running})
    if not running.cancelled():
        running.result()
