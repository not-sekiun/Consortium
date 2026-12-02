from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from consortium.server.server_services import ComponentServices


# Mixin providing access to server services bound at component load or creation. Server
# loaders set the `_services` attribute on the object
class ComponentServicesMixin:
    # Untyped class attribute so get_type_hints() on subclasses (e.g.
    # BaseAgentGeneratorBuildStep) does not try to resolve TYPE_CHECKING-only
    # ComponentServices.
    _services = None

    @property
    def services(self) -> ComponentServices:
        if self._services is None:
            raise RuntimeError(
                f"Services have not been bound to {self!r}. Components must be "
                "loaded or created through the server before accessing `.services`."
            )
        return self._services
