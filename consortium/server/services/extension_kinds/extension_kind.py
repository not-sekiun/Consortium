import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import cast

from consortium.framework._core.extensions import (
    ExtensionMetadata,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionNotFoundError,
)
from consortium.server.models.extension_models import ExtensionType


# What differs between kinds of extension (plugins, event hooks, listener profiles, agent
# profiles), and nothing else. The loader and the registry are the same for every kind:
# they are built with a kind and read these from it. `EntryT` is the class an extension
# author writes (what the manifest entry point names) and `LoadedT` is what the server
# keeps once it is assembled: the same object for plugins and event hooks, a profile
# wrapping the template for listeners and agents.
class ExtensionKind[EntryT: ExtensionMetadata, LoadedT](ABC):
    # The `type` a manifest of this kind declares.
    manifest_type: ExtensionType
    # The base class an entry point must subclass.
    entry_point_type: type[EntryT]
    # Domain-specific framework error(s) that can surface during import or
    # instantiation of an extension. These are distinct from Extension*Error, which
    # describes failures in the loader infrastructure itself (missing manifest,
    # bad entry point, etc.). Domain errors originate in the implementation being
    # loaded and carry their own precise semantics, so they must be re-raised
    # directly rather than wrapped as InternalExtensionError.
    framework_error: type[Exception] | tuple[type[Exception], ...]
    # What the registry raises when no extension of this kind has the ID asked for. The
    # one error the kind still chooses: the REST API and the services that look up a
    # single extension catch it by kind (`PluginNotFoundError`, ...), and each carries
    # its own wire `code`.
    not_found: type[ExtensionNotFoundError]

    # Each loaded extension has a different attribute name for its ID. Provide a way to
    # get the ID regardless of what it is named.
    # TODO: Consider maybe standardizing the extension ID attribute name across
    #  all extensions. If so, remove this method.
    @abstractmethod
    def get_id(self, loaded: LoadedT) -> uuid.UUID: ...

    # Assembles the loaded object once validation is done: profile kinds link and wrap
    # it, plugins bind their services. This does not validate.
    @abstractmethod
    def assemble(self, entry: EntryT) -> LoadedT: ...

    # The object the author wrote, inside what the server keeps: the template a profile
    # wraps, or the extension itself. Services are bound to it.
    def get_entry(self, loaded: LoadedT) -> EntryT:
        # Plugins and event hooks keep the object as it was written.
        return cast(EntryT, loaded)

    # Runs after the registration checks and before the extension is committed to the
    # registry, so an extension it raises for is never left registered. `registered` is
    # the committed extensions of this kind.
    async def on_register(
        self,
        loaded: LoadedT,
        context: dict,
        registered: Sequence[LoadedT],
    ) -> LoadedT:
        return loaded

    # Runs before an extension is deregistered.
    async def on_unregister(
        self,
        loaded: LoadedT,
        context: dict,
    ) -> LoadedT:
        return loaded

    # Runs for every extension of a kind before any of that kind is torn down by
    # `on_shutdown`, so it can cut the extension off from whatever would still reach it
    # while its neighbours tear down. Never raises: it logs what fails and goes on.
    # Stopgap (2026-12-12): only event hooks use this hook, to restore the old shutdown
    # phase "unsubscribe every hook before any hook tears down". A generic hook on every
    # kind for one kind's ordering need is a smell, and a single event hook unload at
    # runtime likely has the same race, which this does not cover. Alternatives are
    # being investigated (reviews: agy-shutdown-prepare-alternatives-*); expect this to
    # be replaced.
    async def on_shutdown_prepare(self, loaded: LoadedT, context: dict) -> None:
        return None

    # Tears the extension down when the server shuts down. Unlike `on_unregister` it
    # has no refusals (a plugin's server restart requirement, a teardown error) because
    # shutdown has to finish: it never raises, it logs what fails and goes on.
    async def on_shutdown(self, loaded: LoadedT, context: dict) -> None:
        return None

    # Whether a failure to load or start `loaded` must abort startup, instead of being
    # logged while the rest of the extensions load.
    def aborts_startup(self, loaded: LoadedT, exc: Exception) -> bool:
        return False
