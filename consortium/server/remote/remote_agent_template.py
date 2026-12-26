import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import JsonValue

from consortium.framework.agents.base_agent_template import (
    Options,
    resolve_agent_generator_parameters,
)
from consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateLabelNotFoundError,
)
from consortium.server.remote.remote_agent_generator import RemoteAgentGenerator

if TYPE_CHECKING:
    from consortium.server.objects.remote_provider_objects import RemoteProvider
    from consortium.server.services.agent_templates_service import (
        AgentTemplatesService,
    )
    from consortium.server.services.payloads_service import PayloadsService


# An agent template as a provider describes it, not checked yet.
@dataclass(frozen=True)
class RemoteAgentTemplateRegistration:
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: list[str]
    agent_type: str
    compatible_listener_types: list[str]
    options: list[Options]
    # Name and description.
    build_steps: list[tuple[str, str]]


# Has the interface of a BaseAgentTemplate, but is made from data and not from a class.
class RemoteAgentTemplate:
    def __init__(
        self,
        remote_provider: RemoteProvider,
        agent_templates_service: AgentTemplatesService,
        payloads_service: PayloadsService,
        registration: RemoteAgentTemplateRegistration,
    ):
        self.remote_provider = remote_provider
        self._agent_templates_service = agent_templates_service
        self._payloads_service = payloads_service
        self.agent_template_id = uuid.uuid4()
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
        self.agent_type = registration.agent_type
        self.compatible_listener_types = set(registration.compatible_listener_types)
        self.options = {option.name: option for option in registration.options}
        self.build_steps = dict(registration.build_steps)

    def __str__(self) -> str:
        return f"'{self.name}' ({self.agent_template_id})"

    def __repr__(self) -> str:
        return (
            f"RemoteAgentTemplate("
            f"agent_template_id={self.agent_template_id!r}, "
            f"label={self.label!r}, "
            f"name={self.name!r}, "
            f"version={self.version!r}, "
            f"agent_type={self.agent_type!r}, "
            f"remote_provider={self.remote_provider!r}"
            f")"
        )

    # The template that has the label now: this one, the one that a provider registered
    # after a reconnect, or none.
    def get_current(self) -> RemoteAgentTemplate | None:
        try:
            agent_template = self._agent_templates_service.get_agent_template_by_label(
                label=self.label
            )
        except AgentTemplateLabelNotFoundError:
            return None
        # An extension may have taken the label.
        return (
            agent_template if isinstance(agent_template, RemoteAgentTemplate) else None
        )

    def reserve_payload_id(self) -> uuid.UUID:
        return self._payloads_service.reserve_resource_id()

    def resolve_parameters(self, parameters: dict[str, Any] | None) -> dict[str, Any]:
        return resolve_agent_generator_parameters(
            agent_template_str=str(self),
            options=self.options,
            parameters=parameters,
        )

    def create_agent_generator(
        self,
        name: str | None = None,
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> RemoteAgentGenerator:
        return RemoteAgentGenerator(
            creating_agent_template=self,
            name=name,
            description=description,
            parameters=self.resolve_parameters(parameters=parameters),
        )

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "agent_template_id": str(self.agent_template_id),
            "label": self.label,
            "name": self.name,
            "description": self.description,
            "version": str(self.version),
            "compatible_framework_version": str(self.compatible_framework_version),
            "authors": list(self.authors),
            # An extension has these. The provider takes care of its own.
            "extension_dependencies": [],
            "third_party_dependencies": [],
            "agent_type": self.agent_type,
            "compatible_listener_types": list(self.compatible_listener_types),
            "options": {
                name: option.to_json() for name, option in self.options.items()
            },
            # A provider checks its options together when a generator starts.
            "validating_function": None,
        }

    def to_json_reference(self) -> dict[str, JsonValue]:
        return {
            "agent_template_id": str(self.agent_template_id),
            "label": self.label,
            "name": self.name,
        }
