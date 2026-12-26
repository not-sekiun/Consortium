import uuid

from loguru import logger

from consortium.framework.listeners.base_listener_template import BaseListenerTemplate
from consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions import (
    ListenerTemplateIDNotFoundError,
    ListenerTemplateLabelInUseError,
    ListenerTemplateLabelNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.remote.remote_listener_template import RemoteListenerTemplate
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.listener_template_kind import (
    ListenerTemplateKind,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# The listener templates in the shared extension registry, which the extensions service
# loads and unloads, and those that remote providers have registered.
class ListenerTemplatesService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        listener_template_kind: ListenerTemplateKind,
    ):
        self._extension_registry = extension_registry
        self._listener_template_kind = listener_template_kind
        self._remote_listener_templates: dict[str, RemoteListenerTemplate] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Listener Templates Service"

    def __repr__(self) -> str:
        return "ListenerTemplatesService()"

    def _get_listener_templates(
        self,
    ) -> list[BaseListenerTemplate | RemoteListenerTemplate]:
        return [
            *self._extension_registry.get_extensions(self._listener_template_kind),
            *self._remote_listener_templates.values(),
        ]

    @log_and_propagate_error_on_service_method
    def add_remote_listener_template(
        self, listener_template: RemoteListenerTemplate
    ) -> None:
        """Adds a listener template that a remote provider has registered.

        Args:
            listener_template: The listener template to add.

        Raises:
            ListenerTemplateLabelInUseError: If an extension or another remote listener
                template already has its label.
        """
        if any(
            other.label == listener_template.label
            for other in [
                *self._extension_registry.get_extensions(),
                *self._remote_listener_templates.values(),
            ]
        ):
            raise ListenerTemplateLabelInUseError(label=listener_template.label)
        self._remote_listener_templates[str(listener_template.listener_template_id)] = (
            listener_template
        )
        self._logger.debug("Added remote listener template: {!r}", listener_template)

    @log_and_propagate_error_on_service_method
    def remove_remote_listener_template_by_listener_template_id(
        self,
        listener_template_id: str | uuid.UUID,
    ) -> None:
        """Removes a listener template of a remote provider by its ID.

        Args:
            listener_template_id: The ID of the remote listener template to remove.

        Raises:
            ListenerTemplateIDNotFoundError: If no remote listener template with the
                given ID is found.
        """
        listener_template = self._remote_listener_templates.pop(
            str(listener_template_id), None
        )
        if listener_template is None:
            raise ListenerTemplateIDNotFoundError(
                extension_id=str(listener_template_id)
            )
        self._logger.debug("Removed remote listener template: {!r}", listener_template)

    @log_and_propagate_error_on_service_method
    def get_listener_template_by_listener_template_id(
        self,
        listener_template_id: str | uuid.UUID,
    ) -> BaseListenerTemplate | RemoteListenerTemplate:
        """Returns a listener template by its ID.

        Args:
            listener_template_id: The ID of the listener template to retrieve.

        Returns:
            The requested listener template.

        Raises:
            ListenerTemplateIDNotFoundError: If no listener template with the given ID
                is found.
        """
        listener_template = self._remote_listener_templates.get(
            str(listener_template_id)
        )
        if listener_template is None:
            listener_template = self._extension_registry.get_extension_by_id(
                self._listener_template_kind, listener_template_id
            )
        self._logger.debug(
            "Retrieved listener template by listener template ID '{}': {!r}",
            listener_template_id,
            listener_template,
        )
        return listener_template

    @log_and_propagate_error_on_service_method
    def get_listener_template_by_label(
        self,
        label: str,
    ) -> BaseListenerTemplate | RemoteListenerTemplate:
        """Returns a listener template by its label.

        Args:
            label: The label of the listener template to retrieve.

        Returns:
            The requested listener template.

        Raises:
            ListenerTemplateLabelNotFoundError: If no listener template with the given
                label is found.
        """
        for listener_template in self._get_listener_templates():
            if listener_template.label == label:
                self._logger.debug(
                    "Retrieved listener template by label '{}': {!r}",
                    label,
                    listener_template,
                )
                return listener_template
        raise ListenerTemplateLabelNotFoundError(
            label=label,
        )

    @log_and_propagate_error_on_service_method
    def get_all_listener_templates(
        self,
    ) -> list[BaseListenerTemplate | RemoteListenerTemplate]:
        """Returns all currently available listener templates, those of remote providers
        included.

        Returns:
            A list of all available listener templates. Empty if there are none.
        """
        all_listener_templates = self._get_listener_templates()
        self._logger.debug(
            "Retrieved all listener templates ({} listener template(s) retrieved)",
            len(all_listener_templates),
        )
        return all_listener_templates
