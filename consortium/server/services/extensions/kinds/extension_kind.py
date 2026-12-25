import asyncio
import uuid
from abc import ABC, abstractmethod
from collections.abc import Coroutine, Sequence
from typing import Any

from pydantic import JsonValue

from consortium.framework._core.extensions import (
    ExtensionMetadata,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionNotFoundError,
)
from consortium.server.models.extension_models import ExtensionType

# How long an extension can take to set up. Setting up can be slow for a good reason.
SETUP_TIMEOUT_SECONDS = 60.0
# How long an extension can take to tear down.
TEARDOWN_TIMEOUT_SECONDS = 10.0
# How long a hook that is cancelled can take to end.
_CANCEL_TIMEOUT_SECONDS = 10.0


# A hook that the server gave up on, or that was cancelled by its own code.
class ExtensionHookInterruptedError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
        self.detail: dict[str, JsonValue] = {}


# Runs a hook, or what calls hooks (a stop, or an event), in a task of its own, so that it
# cannot hold up the server: one that takes longer than `timeout` is cancelled, and left
# behind if it does not end then. It also tells a `CancelledError` of the hook's own (it
# awaited a task that it had cancelled) from a cancellation of the server.
async def run_extension_hook(hook: Coroutine[Any, Any, None], timeout: float) -> None:
    task = asyncio.create_task(hook)
    try:
        await asyncio.wait({task}, timeout=timeout)
    finally:
        # Also when the caller is cancelled.
        in_time = task.done()
        if not in_time:
            task.cancel()
            await asyncio.wait({task}, timeout=_CANCEL_TIMEOUT_SECONDS)
    if not in_time:
        message = f"It did not finish within {timeout:g} seconds and was cancelled."
        if not task.done():
            message += (
                f" It was still running {_CANCEL_TIMEOUT_SECONDS:g} seconds later."
            )
        raise ExtensionHookInterruptedError(message)
    if task.cancelled():
        raise ExtensionHookInterruptedError(
            "A task that it was waiting for was cancelled."
        )
    task.result()


# What differs between kinds of extension (plugins, event hooks, listener templates, agent
# handlers, agent templates), and nothing else. The loader and the registry are the same
# for every kind: they are built with a kind and read these from it. `ExtensionT` is the
# class an extension author writes (what the manifest entry point names). The server keeps
# the instance of it as it is.
class ExtensionKind[ExtensionT: ExtensionMetadata](ABC):
    # The `type` a manifest of this kind declares.
    manifest_type: ExtensionType
    # The base class an entry point must subclass.
    entry_point_type: type[ExtensionT]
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
    def get_id(self, loaded: ExtensionT) -> uuid.UUID: ...

    # Runs after the registration checks and before the extension is committed to the
    # registry, so an extension it raises for is never left registered. `registered` is
    # the committed extensions of this kind.
    async def on_register(
        self,
        loaded: ExtensionT,
        context: dict,
        registered: Sequence[ExtensionT],
    ) -> ExtensionT:
        return loaded

    # Runs before an extension is deregistered.
    async def on_unregister(
        self,
        loaded: ExtensionT,
        context: dict,
    ) -> ExtensionT:
        return loaded

    # Tears the extension down when the server shuts down. Unlike `on_unregister` it
    # has no refusals (a plugin's server restart requirement, a teardown error) because
    # shutdown has to finish: it never raises, it logs what fails and goes on. The
    # context carries `timeout`, the seconds it may wait for the extension to settle
    # (an event hook's running handlers) before tearing it down regardless.
    async def on_shutdown(self, loaded: ExtensionT, context: dict) -> None:
        return None
