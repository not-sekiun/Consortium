import asyncio
import pathlib
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from consortium.framework.event_hooks import EventType
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.event_hooks_service import EventHooksService
from consortium.server.services.extension_loader_services.event_hook_loader_service import (
    EventHookLoaderService,
)
from consortium.server.services.extension_loader_services.plugin_loader_service import (
    PluginLoaderService,
)
from consortium.server.services.extension_registry_services.event_hook_registry_service import (
    EventHookRegistryService,
)
from consortium.server.services.extension_registry_services.plugin_registry_service import (
    PluginRegistryService,
)
from consortium.server.services.plugins_service import PluginsService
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


# The plugins and event hooks services wired the way `build_server_services` wires them:
# a loader, a registry over it, and the service over the registry.
def build_plugins_service(
    app_service,
    plugin_store_service,
    release_service,
    paths_service,
    extension_services,
) -> PluginsService:
    loader = PluginLoaderService(
        app_service=app_service,
        plugin_store_service=plugin_store_service,
        release_service=release_service,
        paths_service=paths_service,
        get_extension_services=extension_services,
    )
    return PluginsService(
        app_service=app_service,
        plugin_store_service=plugin_store_service,
        paths_service=paths_service,
        plugin_registry_service=PluginRegistryService(
            app_service=app_service,
            plugin_store_service=plugin_store_service,
            extension_loader_service=loader,
            extension_framework_directory=paths_service.plugins_directory,
        ),
    )


def build_event_hooks_service(
    events_service, release_service, paths_service, extension_services
) -> EventHooksService:
    loader = EventHookLoaderService(
        release_service=release_service,
        paths_service=paths_service,
        get_extension_services=extension_services,
    )
    return EventHooksService(
        events_service=events_service,
        paths_service=paths_service,
        event_hook_registry_service=EventHookRegistryService(
            extension_loader_service=loader,
            extension_framework_directory=paths_service.event_hooks_directory,
            events_service=events_service,
        ),
    )


# A directory for extensions a test writes, importable as a top-level package with a
# name unique to the test so that their modules never collide in `sys.modules`. Loaders
# import extensions by their path below `consortium_root`, so services under test take
# its parent as the root.
@pytest.fixture
def extension_directory(tmp_path, monkeypatch) -> pathlib.Path:
    monkeypatch.syspath_prepend(str(tmp_path))
    directory = tmp_path / f"extensions_{uuid.uuid4().hex}"
    directory.mkdir()
    return directory
