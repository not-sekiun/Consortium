import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import JsonValue

from consortium.framework._core.extensions import construct_bound
from consortium.framework.listeners.base_listener_template import (
    Options,
    resolve_listener_parameters,
)
from consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions import (
    ListenerTemplateLabelNotFoundError,
)
from consortium.server.remote.remote_listener import RemoteListener

if TYPE_CHECKING:
    from consortium.server.objects.remote_provider_objects import RemoteProvider
    from consortium.server.server_services import ExtensionServices


# A listener template as a provider describes it, not checked yet.
@dataclass(frozen=True)
class RemoteListenerTemplateRegistration:
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: list[str]
    listener_type: str
    options: list[Options]


# Has the interface of a BaseListenerTemplate, but is made from data and not from a class.
class RemoteListenerTemplate:
    def __init__(
        self,
        remote_provider: RemoteProvider,
        services: ExtensionServices,
        registration: RemoteListenerTemplateRegistration,
    ):
        self.remote_provider = remote_provider
        self._services = services
        self.listener_template_id = uuid.uuid4()
        self.label = registration.label
        self.name = registration.name or registration.label
        self.description = registration.description
        self.version = Version(registration.version) if registration.version else None
        self.compatible_framework_version = (
            SpecifierSet(registration.compatible_framework_version)
            if registration.compatible_framework_version
            else None
        )
        self.authors = set(registration.authors)
        self.listener_type = registration.listener_type
        self.options = {option.name: option for option in registration.options}

    def __str__(self) -> str:
        return f"'{self.name}' ({self.listener_template_id})"

    def __repr__(self) -> str:
        return (
            f"RemoteListenerTemplate("
            f"listener_template_id={self.listener_template_id!r}, "
            f"label={self.label!r}, "
            f"name={self.name!r}, "
            f"version={self.version!r}, "
            f"listener_type={self.listener_type!r}, "
            f"remote_provider={self.remote_provider!r}"
            f")"
        )

    # The template that has the label now: this one, the one that a provider registered
    # after a reconnect, or none.
    def get_current(self) -> RemoteListenerTemplate | None:
        try:
            listener_template = self._services.listener_templates_service.get_listener_template_by_label(
                label=self.label
            )
        except ListenerTemplateLabelNotFoundError:
            return None
        # An extension may have taken the label.
        return (
            listener_template
            if isinstance(listener_template, RemoteListenerTemplate)
            else None
        )

    def resolve_parameters(self, parameters: dict[str, Any] | None) -> dict[str, Any]:
        return resolve_listener_parameters(
            listener_template_str=str(self),
            options=self.options,
            parameters=parameters,
        )

    def create_listener(
        self,
        name: str | None = None,
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> RemoteListener:
        # Imported here: the server services import this module.
        from consortium.server.server_services import ListenerServices

        return construct_bound(
            cls=RemoteListener,
            bind=lambda listener: {
                "creating_listener_template": self,
                "_services": ListenerServices.for_listener(
                    services=self._services, listener=listener
                ),
            },
            arguments={
                "name": name,
                "description": description,
                "parameters": self.resolve_parameters(parameters=parameters),
            },
        )

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "listener_template_id": str(self.listener_template_id),
            "label": self.label,
            "name": self.name,
            "description": self.description,
            "version": str(self.version),
            "compatible_framework_version": str(self.compatible_framework_version),
            "authors": list(self.authors),
            # An extension has these. The provider takes care of its own.
            "extension_dependencies": [],
            "third_party_dependencies": [],
            "listener_type": self.listener_type,
            "compatible_agent_templates": [
                agent_template.to_json_reference()
                for agent_template in self._services.agent_templates_service.get_agent_templates_by_compatible_listener_type(
                    listener_type=self.listener_type
                )
            ],
            "options": {
                name: option.to_json() for name, option in self.options.items()
            },
            # A provider checks its options together when a listener starts.
            "validating_function": None,
        }

    def to_json_reference(self) -> dict[str, JsonValue]:
        return {
            "listener_template_id": str(self.listener_template_id),
            "label": self.label,
            "name": self.name,
        }
