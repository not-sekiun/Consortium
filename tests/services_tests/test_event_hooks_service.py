import json
import pathlib
from unittest.mock import MagicMock

import pytest

from consortium.framework.event_hooks import EventType
from consortium.framework.event_hooks._event import Event
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    EventHookNotFoundError,
)
from consortium.server.services.event_hooks_service import EventHooksService
from consortium.server.services.events_service import EventsService
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_HERE = pathlib.Path(__file__).parent
_MOCK_EVENT_HOOKS = _HERE / "mocks" / "event_hooks"
_CONSORTIUM_ROOT = _HERE.parent.parent
_VALID_LABEL = "consortium.tests.services.mock_event_hook_valid"

# Every test runs a real EventHooksService on a real EventsService, over the mock event
# hooks shipped with the tests or event hooks written into a temporary root.


@pytest.fixture(scope="module")
def release_service():
    return ReleaseService(release_json_file=_CONSORTIUM_ROOT / "data" / "release.json")


def _event_hooks_service(
    release_service,
    event_hooks_directory: pathlib.Path,
    consortium_root: pathlib.Path = _CONSORTIUM_ROOT,
):
    return EventHooksService(
        events_service=EventsService(),
        release_service=release_service,
        paths_service=make_mock_paths_service(
            event_hooks_directory=event_hooks_directory,
            consortium_root=consortium_root,
        ),
        get_component_services=MagicMock(),
    )


@pytest.fixture
def event_hooks_service(release_service):
    return _event_hooks_service(release_service, _MOCK_EVENT_HOOKS)


# An event hook that records every event it is triggered with.
@pytest.fixture
async def recording_hook(release_service, component_directory):
    directory = component_directory / "recording"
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
        json.dumps({"entry_point": "event_hook:EventHook", "enabled": True}),
        encoding="utf-8",
    )
    service = _event_hooks_service(
        release_service, component_directory, consortium_root=component_directory.parent
    )
    hook = await service.load_event_hook_from_directory(directory=directory)
    return service, hook


def test_discovery_honours_the_enabled_flag(event_hooks_service):
    assert (
        event_hooks_service.get_event_hook_from_directory(
            directory=_MOCK_EVENT_HOOKS / "mock_event_hook_valid"
        ).label
        == _VALID_LABEL
    )
    disabled = _MOCK_EVENT_HOOKS / "mock_event_hook_disabled"
    assert event_hooks_service.get_event_hook_from_directory(directory=disabled) is None
    assert (
        event_hooks_service.get_event_hook_from_directory(
            directory=disabled, ignore_enabled_flag=True
        )
        is not None
    )


async def test_framework_load_skips_disabled_hooks_and_hooks_that_fail_setup(
    event_hooks_service,
):
    await event_hooks_service.load_framework_event_hooks()

    assert {hook.label for hook in event_hooks_service.get_all_event_hooks()} == {
        _VALID_LABEL,
        "consortium.tests.services.mock_event_hook_teardown_error",
    }


async def test_a_loaded_hook_is_triggered_only_by_its_event_types(recording_hook):
    service, hook = recording_hook

    await service.trigger_event(Event(event_type=EventType.AGENT_REGISTERED))
    await service.trigger_event(Event(event_type=EventType.AGENT_DELETED))

    assert [event.event_type for event in hook.events] == [EventType.AGENT_REGISTERED]


async def test_an_unloaded_hook_is_gone_and_no_longer_triggered(recording_hook):
    service, hook = recording_hook
    assert (
        service.get_event_hook_by_event_hook_id(event_hook_id=hook.event_hook_id)
        is hook
    )

    await service.unload_event_hook_by_event_hook_id(event_hook_id=hook.event_hook_id)
    await service.trigger_event(Event(event_type=EventType.AGENT_REGISTERED))

    assert hook.events == []
    assert service.get_all_event_hooks() == []
    with pytest.raises(EventHookNotFoundError):
        service.get_event_hook_by_event_hook_id(event_hook_id=hook.event_hook_id)


async def test_a_reloaded_hook_is_a_new_instance_that_is_triggered(recording_hook):
    service, old = recording_hook

    new = await service.reload_event_hook_by_event_hook_id(
        event_hook_id=old.event_hook_id
    )
    await service.trigger_event(Event(event_type=EventType.AGENT_REGISTERED))

    assert new.event_hook_id != old.event_hook_id
    assert service.get_all_event_hooks() == [new]
    assert (old.events, len(new.events)) == ([], 1)
