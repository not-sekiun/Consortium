import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.api.models.listener_template_models import ListenerTemplateSort
    from consortium.framework.objects.listener_template_objects import (
        ListenerTemplateProtocol,
    )


class ListenerTemplatesServiceProtocol(Protocol):
    """Gives access to the listener templates of extensions and remote providers."""

    @abstractmethod
    def get(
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
    def get_by_label(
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
    def get_all(
        self,
        listener_type: str | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ListenerTemplateSort = "label",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[ListenerTemplateProtocol]:
        """Returns the listener templates that match every filter, sorted and then
        paged.

        Without arguments, every listener template is returned, those of remote
        providers included, ordered by label.

        Args:
            listener_type: Only listener templates of this listener type.
            ids: Only listener templates with these IDs. An empty collection matches no
                listener templates. IDs that no listener template has, and values that
                are not valid UUIDs, are left out.
            id_prefix: Only listener templates whose ID starts with this. Case and
                hyphens do not matter. A prefix that no UUID can have matches no
                listener templates.
            search: Only listener templates whose label, name or description contains
                this text, ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `label` and `name`
                each ignores case. Listener templates with the same value are ordered by
                ID.
            limit: The most listener templates to return. When `None`, all matching
                listener templates are returned.
            offset: How many matching listener templates to skip, in the order of
                `sort`. Listener templates loaded or unloaded between two calls can
                shift a page.

        Returns:
            The matching listener templates. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """
