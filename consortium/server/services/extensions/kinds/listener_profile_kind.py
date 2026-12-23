import uuid
from collections.abc import Sequence

from consortium.framework._core.extensions import construct_bound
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
        # Framework user passes in the listener type class, instantiate the listener
        # type and bind the template's services so it can query live compatibility.
        # The listener derives its listener type from its creating template, so no
        # class writes here.
        listener_type = construct_bound(
            cls=entry.listener_type,
            bind=lambda listener_type: {"_services": entry._services},
            arguments={},
        )
        entry.listener_type = listener_type
        return ListenerProfile(
            listener=entry.listener,
            listener_template=entry,
            listener_type=listener_type,
        )

    async def on_register(
        self,
        loaded: ListenerProfile,
        context: dict,
        registered: Sequence[ListenerProfile],
    ) -> ListenerProfile:
        # Profiles loaded directly via `ExtensionsService.load_extension()` skip
        # `assemble()`, so bind the template's services onto the listener type here
        # when not already bound.
        if loaded.listener_type._services is None:
            loaded.listener_type._services = loaded.listener_template._services
        return loaded
