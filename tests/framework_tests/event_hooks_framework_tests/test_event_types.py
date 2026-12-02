import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.event_hooks.event_type import EventType
from consortium.server.exceptions.service_exceptions.events_service_exceptions import (
    InvalidEventTypeError,
)
from consortium.server.services.component_registry_services.event_hook_registry_service import (
    EventHookRegistryService,
)
from consortium.server.services.events_service import EventsService


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def events_service():
    return EventsService()


def _make_event_hook_class(event_types=None, label="test.event_hook"):
    namespace = {
        "label": label,
        "name": "Test Event Hook",
        "description": "Event hook used to exercise the event_types contract.",
        "version": "0.1.0",
        "compatible_framework_version": ">=0.1.0a1",
        "authors": {"test"},
    }
    if event_types is not None:
        namespace["event_types"] = event_types
    return type("EventHook", (BaseEventHook,), namespace)


def _make_event_hook(events_service, event_types=None, label="test.event_hook"):
    hook = _make_event_hook_class(event_types=event_types, label=label)()
    hook._services = SimpleNamespace(events_service=events_service)
    return hook


# --- Declaration ---


def test_class_access_returns_the_declared_event_types():
    # Metadata validation reads event_types off the class before any instance exists.
    hook_class = _make_event_hook_class({"START_SERVER"})
    assert hook_class.event_types == {"START_SERVER"}


def test_undeclared_event_types_defaults_to_an_empty_set_on_the_class():
    assert _make_event_hook_class().event_types == set()


def test_an_unloaded_hook_reports_no_subscriptions_even_with_a_declaration(
    events_service,
):
    # `subscribed_event_types` reads live registration state from the events service. A
    # hook that has never been loaded through the registry has no registration there,
    # regardless of what its class body declares.
    hook = _make_event_hook(events_service, {"START_SERVER"})
    assert hook.subscribed_event_types == frozenset()


def test_undeclared_event_types_subscribes_to_nothing(events_service):
    hook = _make_event_hook(events_service)
    assert hook.subscribed_event_types == frozenset()


def test_a_subclass_inherits_the_declaration_of_its_parent():
    parent = _make_event_hook_class({"START_SERVER"}, label="test.parent")
    child_class = type(
        "ChildEventHook",
        (parent,),
        {"label": "test.child", "name": "Child Event Hook"},
    )
    assert child_class.event_types == {"START_SERVER"}


def test_instances_do_not_share_the_declared_set(events_service):
    hook_class = _make_event_hook_class({"START_SERVER"})
    first, second = hook_class(), hook_class()
    first._services = SimpleNamespace(events_service=events_service)
    second._services = SimpleNamespace(events_service=events_service)
    first.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
    assert first.subscribed_event_types == {EventType.PAYLOAD_CREATED}
    # Two instances of the same class have distinct bound `on_triggered` methods, so a
    # runtime subscription made on one is never observed on the other.
    assert second.subscribed_event_types == frozenset()
    assert hook_class.event_types == {"START_SERVER"}


# --- Read-only view ---


def test_view_is_immutable(events_service):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    assert isinstance(hook.subscribed_event_types, frozenset)
    with pytest.raises(AttributeError):
        hook.subscribed_event_types.add(EventType.PAYLOAD_CREATED)


def test_view_cannot_be_rebound(events_service):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    with pytest.raises(AttributeError):
        hook.subscribed_event_types = {EventType.PAYLOAD_CREATED}


# --- Runtime subscription ---


def test_subscribe_updates_the_view(events_service):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    hook.subscribe_to_event_type(EventType.START_SERVER)
    hook.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
    assert hook.subscribed_event_types == {
        EventType.START_SERVER,
        EventType.PAYLOAD_CREATED,
    }


def test_subscribing_does_not_change_the_declaration(events_service):
    hook_class = _make_event_hook_class({"START_SERVER"})
    hook = hook_class()
    hook._services = SimpleNamespace(events_service=events_service)
    hook.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
    assert hook_class.event_types == {"START_SERVER"}


def test_unsubscribe_updates_the_view(events_service):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    hook.subscribe_to_event_type(EventType.START_SERVER)
    hook.unsubscribe_from_event_type(EventType.START_SERVER)
    assert hook.subscribed_event_types == frozenset()


def test_subscribe_accepts_a_plain_string_and_normalizes_it(events_service):
    hook = _make_event_hook(events_service)
    hook.subscribe_to_event_type("PAYLOAD_CREATED")
    assert hook.subscribed_event_types == {EventType.PAYLOAD_CREATED}


def test_subscribe_is_idempotent(events_service):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    hook.subscribe_to_event_type(EventType.START_SERVER)
    hook.subscribe_to_event_type(EventType.START_SERVER)
    assert hook.subscribed_event_types == {EventType.START_SERVER}


def test_unsubscribe_from_an_unhandled_event_type_is_a_no_op(events_service):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    hook.subscribe_to_event_type(EventType.START_SERVER)
    hook.unsubscribe_from_event_type(EventType.PAYLOAD_CREATED)
    assert hook.subscribed_event_types == {EventType.START_SERVER}


def test_subscribe_rejects_an_invalid_event_type(events_service):
    hook = _make_event_hook(events_service)
    with pytest.raises(InvalidEventTypeError):
        hook.subscribe_to_event_type("NOT_AN_EVENT_TYPE")
    assert hook.subscribed_event_types == frozenset()


# --- Registry lifecycle ---


@pytest.mark.anyio
async def test_a_hook_reports_its_declared_types_once_loaded_and_loses_them_on_unload(
    events_service,
):
    hook = _make_event_hook(events_service, {"START_SERVER"})
    registry = EventHookRegistryService(
        component_loader_service=MagicMock(),
        component_framework_directory=pathlib.Path("/tmp"),
        events_service=events_service,
    )

    await registry._component_load_procedure(hook, {})
    assert hook.subscribed_event_types == {EventType.START_SERVER}

    await registry._component_unload_procedure(hook, {})
    assert hook.subscribed_event_types == frozenset()
