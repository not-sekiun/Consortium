"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`ListenerTemplatesServiceError`][consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions.ListenerTemplatesServiceError]
        - [`ListenerTemplateNotFoundError`][consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions.ListenerTemplateNotFoundError]
            - [`ListenerTemplateIDNotFoundError`][consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions.ListenerTemplateIDNotFoundError]
            - [`ListenerTemplateLabelNotFoundError`][consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions.ListenerTemplateLabelNotFoundError]
        - [`ListenerTemplateLabelInUseError`][consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions.ListenerTemplateLabelInUseError]
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class ListenerTemplatesServiceError(BaseServiceError):
    """Base exception for all errors that occur within the listener templates service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "LISTENER_TEMPLATES_SERVICE_ERROR"


class ListenerTemplateNotFoundError(ListenerTemplatesServiceError):
    """Raised when the requested listener template was not found in the listener templates
    service.
    """

    code = "LISTENER_TEMPLATE_NOT_FOUND_ERROR"


class ListenerTemplateIDNotFoundError(
    ListenerTemplateNotFoundError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested listener template with the provided listener template ID
    was not found in the listener templates service.
    """

    code = "LISTENER_TEMPLATE_ID_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "listener template"

    def __init__(self, extension_id: str):
        super().__init__(extension_id=extension_id)
        self.detail = {"listener_template_id": extension_id}


class ListenerTemplateLabelNotFoundError(ListenerTemplateNotFoundError):
    """Raised when the requested listener template with the provided label was not found
    in the listener templates service.
    """

    code = "LISTENER_TEMPLATE_LABEL_NOT_FOUND_ERROR"

    def __init__(self, label: str):
        super().__init__(
            message=(
                f"Failed to find the requested listener template. No listener template "
                f"was found with the provided label '{label}'."
            ),
            detail={"label": label},
        )


class ListenerTemplateLabelInUseError(ListenerTemplatesServiceError):
    """Raised when a remote listener template is added with a label that an extension or
    another remote listener template already has.
    """

    code = "LISTENER_TEMPLATE_LABEL_IN_USE_ERROR"

    def __init__(self, label: str):
        super().__init__(
            message=(
                f"Failed to add the remote listener template. The label '{label}' is "
                f"already in use."
            ),
            detail={"label": label},
        )
