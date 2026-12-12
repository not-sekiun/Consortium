from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from consortium.server.server_services import ExtensionServices


# Mixin providing access to server services bound at extension load or creation. Server
# loaders set the `_services` attribute on the object
class ExtensionServicesMixin:
    # Untyped class attribute so get_type_hints() on subclasses (e.g.
    # BaseAgentGeneratorBuildStep) does not try to resolve TYPE_CHECKING-only
    # ExtensionServices.
    _services = None

    @property
    def services(self) -> ExtensionServices:
        if self._services is None:
            # Not `{self!r}`: a repr may read `.services` itself (an event hook's lists
            # its subscribed event types), which would recurse.
            raise RuntimeError(
                f"Services have not been bound to {type(self).__name__}. Extensions must be "
                "loaded or created through the server before accessing `.services`."
            )
        return self._services
