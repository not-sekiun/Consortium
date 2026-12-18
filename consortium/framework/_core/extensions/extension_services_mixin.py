from typing import TYPE_CHECKING, Any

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


# The one way the server creates an extension object. The bindings (`_services`, a
# creating template, ...) are set on the new instance before `__init__` runs, so an
# author's `__init__` can already use them, and the class itself is never touched.
def construct_bound[T](
    cls: type[T], bindings: dict[str, Any], arguments: dict[str, Any]
) -> T:
    instance = cls.__new__(cls)
    for name, value in bindings.items():
        setattr(instance, name, value)
    instance.__init__(**arguments)
    return instance
