import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import JsonValue

from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.runnables.runnable_status import Status

if TYPE_CHECKING:
    from loguru import Logger

    from consortium.framework.objects.agent_template_objects import (
        AgentTemplateProtocol,
    )


# Structural only and read-only, like `AgentTemplateProtocol`.
class AgentGeneratorProtocol(Protocol):
    """An agent generator, created from the agent template of an extension or a remote
    provider.

    Start, stop and update it through the agent generators service.
    """

    @property
    def agent_generator_id(self) -> uuid.UUID:
        """The unique ID of the generator."""

    @property
    def name(self) -> str:
        """The display name of the generator."""

    @property
    def description(self) -> str:
        """A description of the generator."""

    @property
    def parameters(self) -> dict[str, Any]:
        """The option values it generates with, by option name."""

    @property
    def datetime_created(self) -> datetime:
        """When the generator was created, in UTC."""

    @property
    def agent_type(self) -> str:
        """The name of the agent type of the agents it generates."""

    @property
    def compatible_listener_types(self) -> set[str] | None:
        """The listener types that the generated agents can connect through."""

    @property
    def creating_agent_template(self) -> AgentTemplateProtocol:
        """The agent template that created the generator."""

    @property
    def status(self) -> Status:
        """The state of the generator, and the error that ended its last run, if any."""

    @property
    def logger(self) -> Logger:
        """The system logger of the generator."""

    @property
    def event_logger(self) -> EventLogger:
        """The logger of what clients see of its runs."""

    def to_json(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_event_log_entries: bool = True,
    ) -> dict[str, JsonValue]:
        """Serializes the generator to a JSON-compatible dictionary.

        Args:
            limit: The most event log entries to include.
            offset: The entry to start from. When `None`, the latest entries are
                included.
            include_event_log_entries: Whether to include event log entries at all.
        """

    def to_json_reference(self) -> dict[str, JsonValue]:
        """Serializes the ID, name and agent type of the generator, to refer to it from
        other JSON objects.
        """
