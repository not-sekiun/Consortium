from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from consortium.framework.services import ServerAPI
    from consortium.server.server_services import ExtensionServices


# Mixin providing access to server services bound at extension load or creation. Server
# loaders set the `_services` attribute on the object
class ExtensionServicesMixin:
    # Untyped class attribute so get_type_hints() on subclasses (e.g.
    # BaseAgentGeneratorBuildStep) does not try to resolve TYPE_CHECKING-only
    # ExtensionServices.
    _services = None

    @property
    def server(self) -> ServerAPI:
        """The server API: listeners, agent generators, events and installation facts.

        This is the stable way for an extension to use the server. See
        [`ServerAPI`][consortium.framework.services.ServerAPI].

        Raises:
            RuntimeError: If the extension has not been loaded or created through the
                server yet, for example when it is instantiated directly in a test.
        """
        # Carried inside the bound services, so it reaches every object the server
        # already hands `_services` to without a second binding step.
        return self.services.server_api

    @property
    def services(self) -> ExtensionServices:
        """The server's internal services.

        Not a stable API: names and signatures change without notice. Use
        [`server`][consortium.framework.services.ServerAPI] for anything it covers.

        Raises:
            RuntimeError: If the extension has not been loaded or created through the
                server yet.
        """
        if self._services is None:
            # Not `{self!r}`: a repr may read `.services` itself (an event hook's lists
            # its subscribed event types), which would recurse.
            raise RuntimeError(
                f"Services have not been bound to {type(self).__name__}. Extensions must be "
                "loaded or created through the server before accessing `.services`."
            )
        return self._services
