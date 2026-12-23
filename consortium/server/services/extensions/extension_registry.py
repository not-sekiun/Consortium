import asyncio
import uuid
from collections.abc import Callable
from typing import Any, overload

from consortium.framework._core.extensions import ExtensionMetadata
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ConflictingExtensionLabelError,
    DuplicateExtensionLabelError,
    ExtensionAlreadyRegisteredError,
    ExtensionHasDependentsError,
    ExtensionLabelNotFoundError,
    ExtensionsServiceShuttingDownError,
    ExtensionUnloadInProgressError,
)
from consortium.server.services.extensions.kinds.extension_kind import ExtensionKind


# The one store of loaded extensions, whatever their kind, keyed by label. Labels are
# unique across kinds and an extension can depend on an extension of any kind, so the
# checks that need to see every extension (a label is free, a dependency is loaded,
# nothing depends on what is being unloaded) are made here, under one lock, and not by
# one registry per kind.
#
# An extension is in one of these places:
# - reserved: being loaded. It holds its label, so no other load can take it, and
#   unloading what it depends on is refused, but it is not visible to reads and nothing
#   can depend on it yet. An extension loaded from its directory is not created yet when
#   it is reserved, so what is held is its `DiscoveredExtension`, and the extension
#   itself takes its place on commit;
# - committed: loaded. Commit order is the load order, and a dependency always commits
#   before its dependents, so the reverse is a valid order to tear them down in;
# - unloading: committed, with an unload in progress. It stays committed (visible, and
#   it still counts as a dependency of what depends on it) until the unload finishes, so
#   a failed unload restores it exactly as it was.
#
# `close` ends the registry's life: from then on nothing new can be reserved, committed
# or unloaded, so shutdown can wait for what is in flight to settle and then tear down a
# fixed set. A load that settles after that is refused its commit and cleans up itself.
#
# The lock is never held while extension code runs. Every method below only reads and
# writes the tables, so none awaits inside the lock. Extension code (`__init__`,
# `on_register`, `on_unregister`, ...) runs between calls, with the lock released, which
# is what lets an extension's `on_setup` load another extension without deadlocking.
# For the same reason, taking the lock never suspends, so the cleanup calls on failure
# paths (`release`, `abort_unload`, `finish_unload`) cannot be interrupted half way.
class ExtensionRegistry:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        # Woken whenever a reservation or an unload ends, for `wait_until_settled`. It
        # shares the lock, which `wait` releases while it waits.
        self._settled = asyncio.Condition(self._lock)
        self._closed = False
        self._committed: dict[str, tuple[ExtensionKind, Any]] = {}
        self._reserved: dict[str, tuple[ExtensionKind, Any]] = {}
        self._unloading: set[str] = set()

    async def reserve(
        self,
        kind: ExtensionKind,
        extension: Any,
        validate_dependencies: Callable[[Any, list[Any]], object],
    ) -> None:
        """Takes the label of an extension that is about to load.

        Args:
            kind: The extension's kind.
            extension: The extension, or its `DiscoveredExtension` if it is not created
                yet. Its label, version and dependencies are read.
            validate_dependencies: Called with the extension and the extensions it may
                depend on, which are the committed extensions of every kind that are not
                being unloaded. It raises the error for a dependency that is missing or
                of an incompatible version.

        Raises:
            ExtensionsServiceShuttingDownError: If the registry is closed.
            Exception: `DuplicateExtensionLabelError` if another loaded extension, of
                any kind, has the label.
                `ConflictingExtensionLabelError` if the label is held by an
                extension that is being loaded or unloaded: that extension is not
                registered, so it is not a duplicate yet, but the label is not free,
                and the error names who holds it. Whatever `validate_dependencies`
                raises.
        """
        async with self._lock:
            self.ensure_open()
            label = extension.label
            if label in self._committed and label not in self._unloading:
                raise DuplicateExtensionLabelError(
                    extension_str=str(extension),
                    label=label,
                )
            holder = self._committed.get(label) or self._reserved.get(label)
            if holder is not None:
                raise ConflictingExtensionLabelError(
                    extension_str=str(extension),
                    label=label,
                    conflicting_extension_str=str(holder[1]),
                )
            validate_dependencies(
                extension,
                [
                    committed
                    for committed_label, (_, committed) in self._committed.items()
                    if committed_label not in self._unloading
                ],
            )
            self._reserved[label] = (kind, extension)

    async def commit(self, label: str, loaded: Any) -> None:
        """Makes a reserved extension a loaded one, last in the load order.

        Args:
            label: The reserved label.
            loaded: The extension.

        Raises:
            ExtensionsServiceShuttingDownError: If the registry is closed. The
                reservation is kept: the caller owns the cleanup of the extension, and
                `release`s the label once it is done.
            RuntimeError: If `label` is not reserved. That is a bug in the caller.
        """
        async with self._lock:
            # Shutdown does not take a snapshot with a load still pending, and an
            # extension that committed after it would never be torn down.
            self.ensure_open()
            if label not in self._reserved:
                raise RuntimeError(f"The label '{label}' is not reserved.")
            kind, _ = self._reserved.pop(label)
            self._committed[label] = (kind, loaded)
            self._notify_if_settled()

    async def release(self, label: str) -> None:
        """Gives up the reservation of an extension that failed to load.

        Does nothing if `label` is not reserved, so it is safe on every failure path.
        """
        async with self._lock:
            self._reserved.pop(label, None)
            self._notify_if_settled()

    async def begin_unload(self, label: str) -> tuple[ExtensionKind, Any]:
        """Marks a loaded extension as being unloaded.

        It stays registered until `finish_unload`, or is restored by `abort_unload`.

        Returns:
            The extension's kind and the extension.

        Raises:
            ExtensionsServiceShuttingDownError: If the registry is closed.
            ExtensionLabelNotFoundError: If no extension with the label is loaded.
            ExtensionUnloadInProgressError: If it is already being unloaded.
            ExtensionHasDependentsError: If a loaded or reserved extension, of any kind,
                depends on it.
        """
        async with self._lock:
            self.ensure_open()
            if label not in self._committed:
                raise ExtensionLabelNotFoundError(label=label)
            kind, loaded = self._committed[label]
            if label in self._unloading:
                raise ExtensionUnloadInProgressError(extension_str=str(loaded))
            dependents = self._dependents(label=label, include_reserved=True)
            if dependents:
                raise ExtensionHasDependentsError(
                    extension_str=str(loaded),
                    dependents=", ".join(str(dependent) for dependent in dependents),
                )
            self._unloading.add(label)
            return kind, loaded

    async def finish_unload(self, label: str) -> None:
        """Removes an extension whose unload went through.

        Does nothing if it is already gone.
        """
        async with self._lock:
            self._committed.pop(label, None)
            self._unloading.discard(label)
            self._notify_if_settled()

    async def abort_unload(self, label: str) -> None:
        """Restores an extension whose unload failed, as it was before it began.

        Does nothing if it is not being unloaded.
        """
        async with self._lock:
            self._unloading.discard(label)
            self._notify_if_settled()

    async def discard(self, label: str) -> None:
        """Removes a loaded extension whether or not anything depends on it.

        For shutdown, which tears every extension down after what depends on it and cannot
        stop at a refusal. Does nothing if it is already gone.
        """
        async with self._lock:
            self._committed.pop(label, None)
            self._unloading.discard(label)
            self._notify_if_settled()

    async def close(self) -> None:
        """Refuses every later `reserve`, `commit` and `begin_unload`, for good.

        What is already reserved or being unloaded carries on, and can still release,
        finish or abort: `wait_until_settled` waits for it. Closing twice is harmless.
        """
        async with self._lock:
            self._closed = True

    async def wait_until_settled(self) -> None:
        """Waits until no extension is reserved or being unloaded.

        The lock is not held while waiting. Call it on a closed registry, or new loads
        and unloads can keep it from ever settling. It has no timeout of its own.
        """
        async with self._settled:
            await self._settled.wait_for(
                lambda: not self._reserved and not self._unloading
            )

    def _notify_if_settled(self) -> None:
        # Called with the lock held.
        if not self._reserved and not self._unloading:
            self._settled.notify_all()

    # Reads. They do not await, so each sees the tables in one consistent state without
    # taking the lock.

    def ensure_open(self) -> None:
        """Raises if the registry is closed.

        Raises:
            ExtensionsServiceShuttingDownError: If the registry is closed.
        """
        if self._closed:
            raise ExtensionsServiceShuttingDownError

    def ensure_not_registered(self, kind: ExtensionKind, loaded: Any) -> None:
        """Raises if an extension, by ID, is already loaded, whatever its label is now.

        Raises:
            ExtensionAlreadyRegisteredError: If it is already loaded.
        """
        loaded_id = kind.get_id(loaded)
        for other_kind, other in self._committed.values():
            if other_kind.get_id(other) == loaded_id:
                raise ExtensionAlreadyRegisteredError(
                    extension_str=str(loaded),
                    extension_id=str(loaded_id),
                )

    def get_unsettled_labels(self) -> list[str]:
        """Returns the labels being loaded or unloaded."""
        return sorted({*self._reserved, *self._unloading})

    def get_unloading_labels(self) -> set[str]:
        """Returns the labels of the extensions that are being unloaded."""
        return set(self._unloading)

    def get_entry(self, label: str) -> tuple[ExtensionKind, Any]:
        """Returns the kind and the loaded extension with a label.

        Raises:
            ExtensionLabelNotFoundError: If no extension with the label is loaded.
        """
        try:
            return self._committed[label]
        except KeyError:
            raise ExtensionLabelNotFoundError(label=label) from None

    def is_registered(self, loaded: Any) -> bool:
        """Returns whether this very extension is loaded and not being unloaded."""
        label = getattr(loaded, "label", None)
        entry = self._committed.get(label)
        return entry is not None and entry[1] is loaded and label not in self._unloading

    @overload
    def get_extensions[EntryT: ExtensionMetadata, LoadedT](
        self, kind: ExtensionKind[EntryT, LoadedT]
    ) -> list[LoadedT]: ...

    @overload
    def get_extensions(self, kind: None = None) -> list[Any]: ...

    def get_extensions(self, kind: ExtensionKind | None = None) -> list[Any]:
        """Returns the loaded extensions of a kind, or of every kind, in load order."""
        return [loaded for _, loaded in self.get_entries(kind)]

    def get_extension_by_id[EntryT: ExtensionMetadata, LoadedT](
        self, kind: ExtensionKind[EntryT, LoadedT], extension_id: str | uuid.UUID
    ) -> LoadedT:
        """Returns the loaded extension of a kind with an ID.

        The ID is the one the kind reads off its extensions (`plugin_id`,
        `event_hook_id`, ...): a per-load instance ID, not the label.

        Raises:
            Exception: `kind.not_found` if no extension of that kind with
                the ID is loaded.
        """
        wanted = str(extension_id)
        for loaded in self.get_extensions(kind):
            if str(kind.get_id(loaded)) == wanted:
                return loaded
        raise kind.not_found(extension_id=wanted)

    def get_entries(
        self, kind: ExtensionKind | None = None
    ) -> list[tuple[ExtensionKind, Any]]:
        """Returns the kind and the loaded extension of each, in load order."""
        return [
            (loaded_kind, loaded)
            for loaded_kind, loaded in self._committed.values()
            if kind is None or loaded_kind is kind
        ]

    def get_dependents(self, label: str) -> list[Any]:
        """Returns the loaded extensions that depend on a label, in load order."""
        return self._dependents(label=label, include_reserved=False)

    def _dependents(self, label: str, include_reserved: bool) -> list[Any]:
        entries = list(self._committed.values())
        if include_reserved:
            entries.extend(self._reserved.values())
        return [
            loaded
            for _, loaded in entries
            if loaded.label != label
            and any(
                dependency.name == label for dependency in loaded.extension_dependencies
            )
        ]
