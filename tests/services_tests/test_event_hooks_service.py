import json
import pathlib
from unittest.mock import MagicMock

import pytest

from consortium.framework.event_hooks import EventType
from consortium.framework.service_exceptions.event_hooks_service_exceptions import (
    EventHookNotFoundError,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.conftest import build_event_hooks_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_HERE = pathlib.Path(__file__).parent
_CONSORTIUM_ROOT = _HERE.parent.parent

# Every test runs a real EventHooksService on a real EventsService, over an event hook
# written into a temporary root.


@pytest.fixture(scope="module")
def release_service():
    return ReleaseService(release_json_file=_CONSORTIUM_ROOT / "data" / "release.json")


def _event_hooks_service(
    events_service,
    release_service,
    event_hooks_directory: pathlib.Path,
    consortium_root: pathlib.Path = _CONSORTIUM_ROOT,
):
    return build_event_hooks_service(
        events_service=events_service,
        release_service=release_service,
        paths_service=make_mock_paths_service(
            extensions_directory=event_hooks_directory,
            consortium_root=consortium_root,
        ),
        extension_services=MagicMock(),
    )


@pytest.fixture
def events_service():
    return EventsService()


# An event hook that records every event it is triggered with.
@pytest.fixture
async def recording_hook(events_service, release_service, extension_directory):
    directory = extension_directory / "recording"
    directory.mkdir()
    (directory / "event_hook.py").write_text(
        """from consortium.framework.event_hooks import BaseEventHook, EventType


class EventHook(BaseEventHook):
    label = "tests.recording"
    name = "Recording Event Hook"
    description = "Records the events it is triggered with."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    event_types = {EventType.AGENT_REGISTERED}

    async def on_setup(self):
        self.events = []

    async def on_triggered(self, event):
        self.events.append(event)
""",
        encoding="utf-8",
    )
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "entry_point": "event_hook:EventHook",
                "enabled": True,
                "type": "event-hook",
            }
        ),
        encoding="utf-8",
    )
    wired = _event_hooks_service(
        events_service=events_service,
        release_service=release_service,
        event_hooks_directory=extension_directory,
        consortium_root=extension_directory.parent,
    )
    hook = await wired.extensions.load_extension_from_directory(
        directory=directory, kind=wired.kind
    )
    return wired, hook


async def test_a_loaded_hook_is_triggered_only_by_its_event_types(
    events_service, recording_hook
):
    _, hook = recording_hook

    await events_service.trigger_event(event_type=EventType.AGENT_REGISTERED)
    await events_service.trigger_event(event_type=EventType.AGENT_DELETED)

    assert [event.event_type for event in hook.events] == [EventType.AGENT_REGISTERED]


async def test_an_unloaded_hook_is_gone_and_no_longer_triggered(
    events_service, recording_hook
):
    wired, hook = recording_hook
    service = wired.service
    assert (
        service.get_event_hook_by_event_hook_id(event_hook_id=hook.event_hook_id)
        is hook
    )

    await wired.extensions.unload_extension(label=hook.label)
    await events_service.trigger_event(event_type=EventType.AGENT_REGISTERED)

    assert hook.events == []
    assert service.get_all_event_hooks() == []
    with pytest.raises(EventHookNotFoundError):
        service.get_event_hook_by_event_hook_id(event_hook_id=hook.event_hook_id)


async def test_a_reloaded_hook_is_a_new_instance_that_is_triggered(
    events_service, recording_hook
):
    wired, old = recording_hook
    service = wired.service

    new = await wired.extensions.reload_extension(label=old.label)
    await events_service.trigger_event(event_type=EventType.AGENT_REGISTERED)

    assert new.event_hook_id != old.event_hook_id
    assert service.get_all_event_hooks() == [new]
    assert (old.events, len(new.events)) == ([], 1)
