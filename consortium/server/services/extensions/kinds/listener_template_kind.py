import uuid

from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.framework.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplatesFrameworkError,
)
from consortium.framework.framework_exceptions.listeners_framework_exceptions import (
    ListenersFrameworkError,
)
from consortium.framework.listeners.base_listener_template import BaseListenerTemplate
from consortium.server.exceptions.service_exceptions.listener_templates_service_exceptions import (
    ListenerTemplateIDNotFoundError,
)
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)


class ListenerTemplateKind(ExtensionKind[BaseListenerTemplate]):
    manifest_type = "listener"
    entry_point_type = BaseListenerTemplate
    framework_error = (
        ListenerTemplatesFrameworkError,
        # `ExtensionConfigurationError` is every kind's metadata error (a bad label, version,
        # ...), which no kind-specific base covers.
        ListenersFrameworkError,
        ExtensionConfigurationError,
    )
    # What the registry raises when no extension of this kind has the ID asked for.
    not_found = ListenerTemplateIDNotFoundError

    def get_id(self, loaded: BaseListenerTemplate) -> uuid.UUID:
        return loaded.listener_template_id
