import copy

from pydantic import JsonValue

from consortium.api.models.enums import EventType


class Event:
    """An event, as every handler subscribed to its type receives it.

    All handlers share the same event, so copy `data` before changing it.

    Attributes:
        event_type: The type of the event.
        message: A human-readable description of what happened.
        data: Structured data about the event. What it holds depends on the type.
    """

    def __init__(
        self,
        event_type: EventType,
        message: str = "",
        data: dict[str, JsonValue] | None = None,
    ):
        self.event_type = event_type
        self.message = message
        self.data = data if data is not None else {}

    def __str__(self) -> str:
        return str(self.event_type)

    def __repr__(self) -> str:
        return (
            f"Event("
            f"event_type={self.event_type!r}, "
            f"message={self.message!r}, "
            f"data={self.data!r}"
            f")"
        )

    def to_json(self):
        """Returns the event as JSON-compatible data."""
        return {
            "event_type": str(self.event_type),
            "message": self.message,
            "data": copy.deepcopy(self.data),
        }
