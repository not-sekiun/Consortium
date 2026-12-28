from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from consortium.framework.services.extension_services import (
        ExtensionServicesProtocol,
    )


# Mixin providing access to server services bound at extension load or creation. Server
# loaders set the `_services` attribute on the object. `S` is the services type the
# object's kind is bound with (a listener's `ListenerServicesProtocol`, ...).
class ExtensionServicesMixin[S: ExtensionServicesProtocol = ExtensionServicesProtocol]:
    # Untyped class attribute so get_type_hints() on subclasses (e.g.
    # BaseAgentGeneratorBuildStep) does not try to resolve TYPE_CHECKING-only
    # ExtensionServicesProtocol.
    _services = None

    @property
    def services(self) -> S:
        if self._services is None:
            # Not `{self!r}`: a repr may read `.services` itself (an event hook's lists
            # its subscribed event types), which would recurse.
            raise RuntimeError(
                f"Services have not been bound to {type(self).__name__}. Extensions must be "
                "loaded or created through the server before accessing `.services`."
            )
        return self._services


# The one way the server creates an extension object. The bindings (`_services`, a
# creating template, ...) are computed from the new instance by `bind` and set on it
# before `__init__` runs, so an author's `__init__` can already use them, services that
# hold the object can be built, and the class itself is never touched.
def construct_bound[T](
    cls: type[T], bind: Callable[[T], dict[str, Any]], arguments: dict[str, Any]
) -> T:
    instance = cls.__new__(cls)
    for name, value in bind(instance).items():
        setattr(instance, name, value)
    instance.__init__(**arguments)
    return instance
