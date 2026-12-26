import uuid

from loguru import logger

from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateIDNotFoundError,
    AgentTemplateLabelInUseError,
    AgentTemplateLabelNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.remote.remote_agent_template import RemoteAgentTemplate
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.agent_template_kind import (
    AgentTemplateKind,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# The agent templates in the shared extension registry, which the extensions service loads
# and unloads, and those that remote providers have registered.
class AgentTemplatesService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        agent_template_kind: AgentTemplateKind,
    ):
        self._extension_registry = extension_registry
        self._agent_template_kind = agent_template_kind
        self._remote_agent_templates: dict[str, RemoteAgentTemplate] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return "Agent Templates Service"

    def __repr__(self) -> str:
        return "AgentTemplatesService()"

    def _get_agent_templates(self) -> list[BaseAgentTemplate | RemoteAgentTemplate]:
        return [
            *self._extension_registry.get_extensions(self._agent_template_kind),
            *self._remote_agent_templates.values(),
        ]

    @log_and_propagate_error_on_service_method
    def add_remote_agent_template(self, agent_template: RemoteAgentTemplate) -> None:
        """Adds an agent template that a remote provider has registered.

        Args:
            agent_template: The agent template to add.

        Raises:
            AgentTemplateLabelInUseError: If an extension or another remote agent
                template already has its label.
        """
        if any(
            other.label == agent_template.label
            for other in [
                *self._extension_registry.get_extensions(),
                *self._remote_agent_templates.values(),
            ]
        ):
            raise AgentTemplateLabelInUseError(label=agent_template.label)
        self._remote_agent_templates[str(agent_template.agent_template_id)] = (
            agent_template
        )
        self._logger.debug("Added remote agent template: {!r}", agent_template)

    @log_and_propagate_error_on_service_method
    def remove_remote_agent_template_by_agent_template_id(
        self,
        agent_template_id: str | uuid.UUID,
    ) -> None:
        """Removes an agent template of a remote provider by its ID.

        Args:
            agent_template_id: The ID of the remote agent template to remove.

        Raises:
            AgentTemplateIDNotFoundError: If no remote agent template with the given ID
                is found.
        """
        agent_template = self._remote_agent_templates.pop(str(agent_template_id), None)
        if agent_template is None:
            raise AgentTemplateIDNotFoundError(extension_id=str(agent_template_id))
        self._logger.debug("Removed remote agent template: {!r}", agent_template)

    @log_and_propagate_error_on_service_method
    def get_agent_template_by_agent_template_id(
        self,
        agent_template_id: str | uuid.UUID,
    ) -> BaseAgentTemplate | RemoteAgentTemplate:
        """Returns an agent template by its ID.

        Args:
            agent_template_id: The ID of the agent template to retrieve.

        Returns:
            The requested agent template.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID is
                found.
        """
        agent_template = self._remote_agent_templates.get(str(agent_template_id))
        if agent_template is None:
            agent_template = self._extension_registry.get_extension_by_id(
                self._agent_template_kind, agent_template_id
            )
        self._logger.debug(
            "Retrieved agent template by agent template ID '{}': {!r}",
            agent_template_id,
            agent_template,
        )
        return agent_template

    @log_and_propagate_error_on_service_method
    def get_agent_template_by_label(
        self, label: str
    ) -> BaseAgentTemplate | RemoteAgentTemplate:
        """Returns an agent template by its label.

        Args:
            label: The label of the agent template to retrieve.

        Returns:
            The requested agent template.

        Raises:
            AgentTemplateLabelNotFoundError: If no agent template with the given label
                is found.
        """
        for agent_template in self._get_agent_templates():
            if agent_template.label == label:
                self._logger.debug(
                    "Retrieved agent template by label '{}': {!r}",
                    label,
                    agent_template,
                )
                return agent_template
        raise AgentTemplateLabelNotFoundError(
            label=label,
        )

    @log_and_propagate_error_on_service_method
    def get_agent_templates_by_compatible_listener_type(
        self, listener_type: str
    ) -> list[BaseAgentTemplate | RemoteAgentTemplate]:
        """Returns the agent templates that declare a listener type compatible.

        Args:
            listener_type: The listener type to look for in each template's
                `compatible_listener_types`.

        Returns:
            The compatible agent templates, in the order they were loaded, those of
            remote providers last. Empty if there are none.
        """
        agent_templates = [
            agent_template
            for agent_template in self._get_agent_templates()
            if listener_type in agent_template.compatible_listener_types
        ]
        self._logger.debug(
            "Retrieved agent templates compatible with listener type '{}' ({} agent "
            "template(s) retrieved)",
            listener_type,
            len(agent_templates),
        )
        return agent_templates

    @log_and_propagate_error_on_service_method
    def get_all_agent_templates(
        self,
    ) -> list[BaseAgentTemplate | RemoteAgentTemplate]:
        """Returns all currently available agent templates, those of remote providers
        included.

        Returns:
            A list of all available agent templates. Empty if there are none.
        """
        all_agent_templates = self._get_agent_templates()
        self._logger.debug(
            "Retrieved all agent templates ({} agent template(s) retrieved)",
            len(all_agent_templates),
        )
        return all_agent_templates
