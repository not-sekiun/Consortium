import uuid
from typing import TYPE_CHECKING, Any, Protocol

from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import JsonValue

if TYPE_CHECKING:
    from consortium.framework.objects.agent_generator_objects import (
        AgentGeneratorProtocol,
    )


# Structural only: an agent template of an extension is a `BaseAgentTemplate`, one of a
# remote provider is not. Read-only, because the two declare their attributes with
# different types.
class AgentTemplateProtocol(Protocol):
    """An agent template, from an extension or a remote provider."""

    @property
    def agent_template_id(self) -> uuid.UUID:
        """The unique ID of the template, which changes each time it is loaded or its
        remote provider reconnects.
        """

    @property
    def label(self) -> str:
        """The label of the template, which stays the same between restarts."""

    @property
    def name(self) -> str | None:
        """The display name of the template."""

    @property
    def description(self) -> str:
        """A description of the template."""

    @property
    def version(self) -> Version | str | None:
        """The version of the template, as a `Version`, or `None` if it has none."""

    @property
    def compatible_framework_version(self) -> SpecifierSet | str | None:
        """The versions of the framework that the template supports, as a
        `SpecifierSet`, or `None` if it does not say.
        """

    @property
    def authors(self) -> set[str] | None:
        """The authors of the template."""

    @property
    def agent_type(self) -> str:
        """The name of the agent type of the agents it generates."""

    @property
    def compatible_listener_types(self) -> set[str] | None:
        """The listener types that the generated agents can connect through."""

    @property
    def options(self) -> Any:
        """The options that a generator can be configured with, by option name."""

    def create_agent_generator(
        self,
        name: str | None = None,
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> AgentGeneratorProtocol:
        """Creates an agent generator, without adding it to the server.

        To add it too, use
        `AgentGeneratorsServiceProtocol.create_agent_generator_from_agent_template_by_agent_template_id`.

        Args:
            name: The display name of the generator. When `None`, a random name is
                generated.
            description: A description of the generator.
            parameters: The option values, by option name. Options that are left out get
                their default value.

        Raises:
            AgentTemplateOptionError: If the template rejects `parameters`.
            AgentGeneratorCreationParameterTypeError: If `name` or `description` is not
                a string.
        """

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the template to a JSON-compatible dictionary."""

    def to_json_reference(self) -> dict[str, JsonValue]:
        """Serializes the ID, label and name of the template, to refer to it from other
        JSON objects.
        """
