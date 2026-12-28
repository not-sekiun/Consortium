import uuid
from abc import abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.objects.listener_template_objects import (
        ListenerTemplateProtocol,
    )


class ListenerTemplatesServiceProtocol(Protocol):
    """Gives access to the listener templates of extensions and remote providers."""

    @abstractmethod
    def get_listener_template_by_listener_template_id(
        self,
        listener_template_id: str | uuid.UUID,
    ) -> ListenerTemplateProtocol:
        """Returns a listener template by its ID.

        Args:
            listener_template_id: The ID of the listener template to retrieve.

        Returns:
            The requested listener template.

        Raises:
            ListenerTemplateIDNotFoundError: If no listener template with the given ID
                is found.
        """

    @abstractmethod
    def get_listener_template_by_label(
        self,
        label: str,
    ) -> ListenerTemplateProtocol:
        """Returns a listener template by its label.

        Args:
            label: The label of the listener template to retrieve.

        Returns:
            The requested listener template.

        Raises:
            ListenerTemplateLabelNotFoundError: If no listener template with the given
                label is found.
        """

    @abstractmethod
    def get_all_listener_templates(
        self,
    ) -> Sequence[ListenerTemplateProtocol]:
        """Returns all currently available listener templates, those of remote providers
        included.

        Returns:
            A list of all available listener templates. Empty if there are none.
        """
