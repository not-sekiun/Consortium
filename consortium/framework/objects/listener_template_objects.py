import uuid
from typing import TYPE_CHECKING, Any, Protocol

from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import JsonValue

if TYPE_CHECKING:
    from consortium.framework.listeners import BaseListener


# Structural only and read-only, like `AgentTemplateProtocol`.
class ListenerTemplateProtocol(Protocol):
    """A listener template, from an extension or a remote provider."""

    @property
    def listener_template_id(self) -> uuid.UUID:
        """The unique ID of the template, which changes when the server restarts."""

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
    def listener_type(self) -> str:
        """The name of the listener type of the listeners it creates."""

    @property
    def options(self) -> Any:
        """The options that a listener can be configured with, by option name."""

    def create_listener(
        self,
        name: str | None = None,
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> BaseListener:
        """Creates a listener, without adding it to the server.

        To add it too, use
        `ListenersServiceProtocol.create_listener_from_listener_template_by_listener_template_id`.

        Args:
            name: The display name of the listener. When `None`, a random name is
                generated.
            description: A description of the listener.
            parameters: The option values, by option name. Options that are left out get
                their default value.

        Raises:
            ListenerTemplateOptionError: If the template rejects `parameters`.
        """

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the template to a JSON-compatible dictionary."""

    def to_json_reference(self) -> dict[str, JsonValue]:
        """Serializes the ID, label and name of the template, to refer to it from other
        JSON objects.
        """
