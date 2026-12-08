import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from consortium.framework.event_hooks import EventType


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@dataclass
class RecordedEvent:
    event_type: EventType
    message: str
    data: Any


class RecordingEventsService:
    """Lightweight EventsService double that records triggered events without patching asyncio."""

    def __init__(self) -> None:
        self.events: list[RecordedEvent] = []

    async def trigger_event(
        self,
        event_type: EventType,
        message: str,
        data: Any,
    ) -> None:
        self.events.append(
            RecordedEvent(event_type=event_type, message=message, data=data)
        )

    def events_of_type(self, event_type: EventType) -> list[RecordedEvent]:
        return [e for e in self.events if e.event_type == event_type]

    def clear(self) -> None:
        self.events.clear()


async def flush_background_tasks() -> None:
    """Yield to the event loop so scheduled background event tasks run."""
    await asyncio.sleep(0)
    await asyncio.sleep(0)
