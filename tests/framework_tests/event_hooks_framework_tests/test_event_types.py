from types import SimpleNamespace

import pytest

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.service_exceptions.events_service_exceptions import (
    InvalidEventTypeError,
)
from consortium.server.services.events_service import EventsService

# How a loaded hook's declaration becomes live subscriptions (and stops being one on
# unload) is covered through the real registry in
# tests/services_tests/test_event_hook_registry_service.py. These tests cover the hook's
# own side of the contract: the class-level declaration and the runtime subscription API.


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


# The loaders bind an extension's services by setting `_services`; there is no public
# setter, and a hook needs only the events service for its subscription API.
def _bind(hook: BaseEventHook, events_service: EventsService) -> BaseEventHook:
    hook._services = SimpleNamespace(events=events_service)
    return hook


@pytest.fixture
def events_service():
    return EventsService()


# The declaration is read off the class before any instance exists (metadata validation
# does), defaults to empty, is inherited by subclasses, and runtime subscriptions never
# write back to it.
def test_the_declaration_lives_on_the_class(events_service):
    assert _make_event_hook_class().event_types == set()

    parent = _make_event_hook_class({"SERVER_STARTED"}, label="test.parent")
    child = type("ChildEventHook", (parent,), {"label": "test.child", "name": "Child"})
    assert parent.event_types == {"SERVER_STARTED"}
    assert child.event_types == {"SERVER_STARTED"}

    _bind(parent(), events_service).subscribe_to_event_type(EventType.PAYLOAD_CREATED)
    assert parent.event_types == {"SERVER_STARTED"}


# `subscribed_event_types` reads live registration state from the events service, so a
# hook that was never loaded through the registry has no subscriptions whatever its class
# declares. The view is read-only: it can be neither mutated nor rebound.
@pytest.mark.parametrize("declared", [None, {"SERVER_STARTED"}])
def test_an_unloaded_hook_has_a_read_only_empty_view(events_service, declared):
    hook = _bind(_make_event_hook_class(declared)(), events_service)

    assert hook.subscribed_event_types == frozenset()
    with pytest.raises(AttributeError):
        hook.subscribed_event_types.add(EventType.PAYLOAD_CREATED)
    with pytest.raises(AttributeError):
        hook.subscribed_event_types = {EventType.PAYLOAD_CREATED}


# A hook with no services bound yet (instantiated, not loaded by the server) cannot read
# its subscriptions and says so, but its repr, which lists them, still works.
def test_a_hook_without_services_refuses_subscriptions_but_has_a_repr():
    hook = _make_event_hook_class({"SERVER_STARTED"})()

    with pytest.raises(RuntimeError, match="Services have not been bound to EventHook"):
        _ = hook.subscribed_event_types
    assert "subscribed_event_types='unbound'" in repr(hook)


# Subscribing accepts an EventType or its name and is idempotent; unsubscribing from a
# type the hook does not handle is a no-op.
def test_runtime_subscriptions_update_the_view(events_service):
    hook = _bind(_make_event_hook_class({"SERVER_STARTED"})(), events_service)

    hook.subscribe_to_event_type(EventType.SERVER_STARTED)
    hook.subscribe_to_event_type(EventType.SERVER_STARTED)
    hook.subscribe_to_event_type("PAYLOAD_CREATED")
    assert hook.subscribed_event_types == {
        EventType.SERVER_STARTED,
        EventType.PAYLOAD_CREATED,
    }

    hook.unsubscribe_from_event_type(EventType.PAYLOAD_CREATED)
    hook.unsubscribe_from_event_type(EventType.AGENT_REGISTERED)
    assert hook.subscribed_event_types == {EventType.SERVER_STARTED}

    with pytest.raises(InvalidEventTypeError):
        hook.subscribe_to_event_type("NOT_AN_EVENT_TYPE")
    assert hook.subscribed_event_types == {EventType.SERVER_STARTED}


# Two instances of the same class have distinct bound `on_triggered` methods, so a
# runtime subscription made on one is never observed on the other.
def test_instances_do_not_share_subscriptions(events_service):
    hook_class = _make_event_hook_class({"SERVER_STARTED"})
    first = _bind(hook_class(), events_service)
    second = _bind(hook_class(), events_service)

    first.subscribe_to_event_type(EventType.PAYLOAD_CREATED)

    assert first.subscribed_event_types == {EventType.PAYLOAD_CREATED}
    assert second.subscribed_event_types == frozenset()
