import asyncio
import pathlib
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from consortium.framework.event_hooks import EventType
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.server_config_service import ServerConfigService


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


def make_app_service() -> AppService:
    """A real, unprepared AppService on a local config, for services that take one."""
    return AppService(
        server_config_service=ServerConfigService(
            server_config=ServerConfigModel(local_host="127.0.0.1", local_port=0)
        )
    )


# A directory for components a test writes, importable as a top-level package with a
# name unique to the test so that their modules never collide in `sys.modules`. Loaders
# import components by their path below `consortium_root`, so services under test take
# its parent as the root.
@pytest.fixture
def component_directory(tmp_path, monkeypatch) -> pathlib.Path:
    monkeypatch.syspath_prepend(str(tmp_path))
    directory = tmp_path / f"components_{uuid.uuid4().hex}"
    directory.mkdir()
    return directory
