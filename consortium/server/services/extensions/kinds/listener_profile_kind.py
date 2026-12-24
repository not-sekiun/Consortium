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
from consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions import (
    ListenerProfileNotFoundError,
)
from consortium.server.objects.c2_profile_objects import ListenerProfile
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)


class ListenerProfileKind(ExtensionKind[BaseListenerTemplate, ListenerProfile]):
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
    not_found = ListenerProfileNotFoundError

    def get_id(self, loaded: ListenerProfile) -> uuid.UUID:
        return loaded.listener_profile_id

    def get_entry(self, loaded: ListenerProfile) -> BaseListenerTemplate:
        return loaded.listener_template

    def assemble(self, entry: BaseListenerTemplate) -> ListenerProfile:
        return ListenerProfile(
            listener=entry.listener,
            listener_template=entry,
            listener_type=entry.listener_type,
        )
