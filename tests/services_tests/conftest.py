import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from consortium.framework.event_hooks import EventType
from consortium.server.database.engine import create_session_factory
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.event_hooks_service import EventHooksService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.plugins_service import PluginsService
from tests.database_helpers import create_in_memory_test_engine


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
    """A real, unprepared AppService, for services that take one."""
    return AppService()


# A per-kind service wired the way `build_server_services` wires it: one registry, an
# extensions service over it that loads from `extensions_directory` (that of
# `paths_service` when it is not given), and the per-kind service as a view over the
# registry. The per-kind service does not load anything, so a test loads through
# `extensions` with the `kind`.
@dataclass
class KindServices[ServiceT]:
    service: ServiceT
    extensions: ExtensionsService
    kind: Any


def build_plugins_service(
    app_service,
    release_service,
    paths_service,
    extension_services,
    extensions_directory: pathlib.Path | None = None,
) -> KindServices[PluginsService]:
    kind = PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel())
    registry = ExtensionRegistry()
    extensions_service = ExtensionsService(
        kinds=[kind],
        registry=registry,
        release_service=release_service,
        paths_service=paths_service,
        app_service=app_service,
        get_extension_services=extension_services,
        extensions_directory=extensions_directory or paths_service.extensions_directory,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    return KindServices(
        service=PluginsService(
            extension_registry=registry,
            plugin_kind=kind,
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        ),
        extensions=extensions_service,
        kind=kind,
    )


def build_event_hooks_service(
    events_service,
    release_service,
    paths_service,
    extension_services,
    extensions_directory: pathlib.Path | None = None,
) -> KindServices[EventHooksService]:
    kind = EventHookKind(
        events_service=events_service, extension_timeouts=ExtensionTimeoutsConfigModel()
    )
    registry = ExtensionRegistry()
    extensions_service = ExtensionsService(
        kinds=[kind],
        registry=registry,
        release_service=release_service,
        paths_service=paths_service,
        app_service=make_app_service(),
        get_extension_services=extension_services,
        extensions_directory=(
            extensions_directory or paths_service.extensions_directory
        ),
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    return KindServices(
        service=EventHooksService(
            events_service=events_service,
            extension_registry=registry,
            event_hook_kind=kind,
        ),
        extensions=extensions_service,
        kind=kind,
    )


# The time limits of the services under test. `with_extension_timeouts` shortens them for a
# test, so that waiting for one to run out does not take seconds.
@pytest.fixture
def extension_timeouts() -> ExtensionTimeoutsConfigModel:
    return ExtensionTimeoutsConfigModel()


def with_extension_timeouts(**limits: float) -> pytest.MarkDecorator:
    return pytest.mark.parametrize(
        "extension_timeouts", [ExtensionTimeoutsConfigModel(**limits)]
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


@pytest.fixture
async def repository_database() -> AsyncIterator[RepositoryDatabase]:
    engine = await create_in_memory_test_engine()
    try:
        yield RepositoryDatabase(session_factory=create_session_factory(engine=engine))
    finally:
        await engine.dispose()
