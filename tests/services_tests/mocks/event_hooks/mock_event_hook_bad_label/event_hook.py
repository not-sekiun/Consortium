from consortium.framework.event_hooks import BaseEventHook


# The label is not valid, so defining the class raises InvalidExtensionLabelError.
class EventHook(BaseEventHook):
    label = "mock event hook bad label"
