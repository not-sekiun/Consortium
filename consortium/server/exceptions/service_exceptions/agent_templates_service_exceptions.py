"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`AgentTemplatesServiceError`][consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions.AgentTemplatesServiceError]
        - [`AgentTemplateNotFoundError`][consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions.AgentTemplateNotFoundError]
            - [`AgentTemplateIDNotFoundError`][consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions.AgentTemplateIDNotFoundError]
            - [`AgentTemplateLabelNotFoundError`][consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions.AgentTemplateLabelNotFoundError]
        - [`AgentTemplateLabelInUseError`][consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions.AgentTemplateLabelInUseError]
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class AgentTemplatesServiceError(BaseServiceError):
    """Base exception for all errors that occur within the agent templates service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "AGENT_TEMPLATES_SERVICE_ERROR"


class AgentTemplateNotFoundError(AgentTemplatesServiceError):
    """Raised when the requested agent template was not found in the agent templates
    service.
    """

    code = "AGENT_TEMPLATE_NOT_FOUND_ERROR"


class AgentTemplateIDNotFoundError(
    AgentTemplateNotFoundError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested agent template with the provided agent template ID was
    not found in the agent templates service.
    """

    code = "AGENT_TEMPLATE_ID_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "agent template"

    def __init__(self, extension_id: str):
        super().__init__(extension_id=extension_id)
        self.detail = {"agent_template_id": extension_id}


class AgentTemplateLabelNotFoundError(AgentTemplateNotFoundError):
    """Raised when the requested agent template with the provided label was not found in
    the agent templates service.
    """

    code = "AGENT_TEMPLATE_LABEL_NOT_FOUND_ERROR"

    def __init__(self, label: str):
        super().__init__(
            message=(
                f"Failed to find the requested agent template. No agent template was "
                f"found with the provided label '{label}'."
            ),
            detail={"label": label},
        )


class AgentTemplateLabelInUseError(AgentTemplatesServiceError):
    """Raised when a remote agent template is added with a label that an extension or
    another remote agent template already has.
    """

    code = "AGENT_TEMPLATE_LABEL_IN_USE_ERROR"

    def __init__(self, label: str):
        super().__init__(
            message=(
                f"Failed to add the remote agent template. The label '{label}' is "
                f"already in use."
            ),
            detail={"label": label},
        )
