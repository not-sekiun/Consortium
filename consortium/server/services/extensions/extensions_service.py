import asyncio
import functools
import pathlib
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any, overload

from loguru import logger

from consortium.api.models.enums import State
from consortium.framework._core.extensions import (
    ExtensionMetadata,
    ExtensionServicesMixin,
)
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyError,
    ExtensionDiscoveryFileSystemError,
    ExtensionLoadingError,
    ExtensionRequiresServerRestartError,
    ExtensionsServiceShuttingDownError,
    ExtensionStillStartingError,
    InternalExtensionError,
    InvalidExtensionManifestFileSchemaError,
)
from consortium.server.models.extension_models import (
    ExtensionManifestModel,
    ExtensionType,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.app_service import AppService
from consortium.server.services.extensions.extension_discovery import (
    MANIFEST_FILE_NAME,
    find_extension_manifests,
    find_hidden_extension_manifests,
)
from consortium.server.services.extensions.extension_load_order import (
    resolve_extension_load_order,
    validate_extension_dependencies,
)
from consortium.server.services.extensions.extension_loader_service import (
    DiscoveredExtension,
    ExtensionLoaderService,
    read_extension_manifest,
)
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)
from consortium.server.services.paths_service import PathsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils.background_task_utils import (
    TaskInterruptedError,
    run_with_time_limit,
)
from consortium.server.utils.error_utils import (
    is_domain_error,
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.filesystem_utils import wrap_filesystem_errors


# What `ExtensionsService.discover_extensions` found. Internal: nothing here crosses
# the API.
@dataclass
class DiscoveryResult:
    # The extensions that were imported, in directory order. None is created yet.
    found: list[DiscoveredExtension] = field(default_factory=list)
    # The root directories of the extensions that are disabled, each by its manifest or
    # by its type.
    disabled: list[pathlib.Path] = field(default_factory=list)
    # The root directory of each extension that failed to import, with the error.
    errored: list[tuple[pathlib.Path, Exception]] = field(default_factory=list)


# Loads, unloads, reloads, starts and shuts down extensions of every kind in one
# registry. It is the only thing that loads or unloads extensions: the per-kind services
# are views over the same registry (it is built outside and passed in, so they can share
# it). What differs per kind comes from the `ExtensionKind`s it is built with.
#
# The order of `kinds` is the kinds' priority, and it matters: extensions that are
# independent of each other load in that order, and shut down in the reverse of it. The
# intended order is listener template, agent handler, agent template, event hook, plugin.
# This lets hooks subscribe before plugins emit events from setup. On shutdown, plugins
# stop and tear down before the hooks that listen to them and the templates they use.
class ExtensionsService:
    def __init__(
        self,
        kinds: Sequence[ExtensionKind],
        registry: ExtensionRegistry,
        release_service: ReleaseService,
        paths_service: PathsService,
        app_service: AppService,
        get_extension_services: Callable[[str], Any],
        extensions_directory: pathlib.Path,
    ) -> None:
        self._extensions_directory = extensions_directory
        self._app_service = app_service
        self._get_extension_services = get_extension_services
        self._kinds = list(kinds)
        # The position of a kind in `kinds`: the lower, the earlier it loads.
        self._kind_priorities = {kind: index for index, kind in enumerate(kinds)}
        # The cleanups shutdown is not doing itself: of a load refused its commit, and
        # of an unload shutdown left alone that then failed. Shutdown waits for them;
        # holding them also keeps them from being garbage collected while they run.
        self._shutdown_cleanups: set[asyncio.Task] = set()
        # Set when a cleanup is added, so shutdown's wait for them sees a late one.
        self._shutdown_cleanup_added = asyncio.Event()
        # The labels shutdown left to the unloads under way when it gave up waiting:
        # the unload owns the extension's cleanup, even if it then fails.
        self._left_to_unload: set[str] = set()
        # What shutdown waits for an extension to settle before tearing it down, for
        # the cleanups that run after it began.
        self._shutdown_timeout: float = 5
        # The kind of a manifest is the one that declares its `type`, so two kinds
        # cannot share one.
        self._kinds_by_type = {kind.manifest_type: kind for kind in kinds}
        if len(self._kinds_by_type) != len(kinds):
            raise ValueError("Two extension kinds declare the same manifest type.")
        self._loaders: dict[ExtensionKind, ExtensionLoaderService] = {
            kind: ExtensionLoaderService(
                kind=kind,
                release_service=release_service,
                paths_service=paths_service,
                get_extension_services=get_extension_services,
            )
            for kind in kinds
        }
        self._registry = registry
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started Extensions Service")

    def __str__(self):
        return "Extensions Service"

    def __repr__(self):
        return "ExtensionsService()"

    def _get_loader(self, kind: ExtensionKind) -> ExtensionLoaderService:
        try:
            return self._loaders[kind]
        except KeyError:
            raise ValueError(
                f"{type(kind).__name__} is not one of this service's extension kinds."
            ) from None

    def _find_kind_of_extension(self, directory: pathlib.Path) -> ExtensionKind:
        manifest = read_extension_manifest(
            extension_directory=directory,
            manifest_file_path=directory / MANIFEST_FILE_NAME,
        )
        return self._kind_of_manifest(directory=directory, manifest=manifest)

    def _kind_of_manifest(
        self, directory: pathlib.Path, manifest: ExtensionManifestModel
    ) -> ExtensionKind:
        try:
            return self._kinds_by_type[manifest.type]
        except KeyError:
            raise InvalidExtensionManifestFileSchemaError(
                extension_directory=str(directory),
                json_schema_error_message=(
                    f"The extension type '{manifest.type}' is not one this server "
                    f"loads. It is one of: {', '.join(sorted(self._kinds_by_type))}."
                ),
            ) from None

    @log_and_propagate_error_on_service_method
    def discover_extensions(
        self,
        directory: pathlib.Path | None = None,
        ignore_enabled: bool = False,
        disabled_types: Collection[ExtensionType] = (),
    ) -> DiscoveryResult:
        """Imports every extension under a directory without creating or registering it.

        The directory is walked once. Each extension's kind is the `type` its manifest
        declares, and it is imported by that kind's loader. A disabled extension (as
        `enabled: false` in its `manifest.json` says) is not imported unless
        `ignore_enabled` is `True`. One extension failing to import does not stop
        the others: it is returned in `errored`.

        Args:
            directory: The directory to search. Defaults to the framework extensions
                directory.
            ignore_enabled: When `True`, bypasses the `enabled` check of every manifest.
            disabled_types: The extension types to treat as disabled, whatever the
                manifests and `ignore_enabled` say.

        Returns:
            The extensions found, the directories of the disabled ones, and the
            directory and error of each one that failed to import. The error is an
            `Extension*Error`.

        Raises:
            ExtensionDiscoveryFileSystemError: If the recursive scan of `directory`
                fails at the filesystem level. This happens before any extension is
                imported, so unlike an import failure it is raised, not collected.
        """
        if directory is None:
            directory = self._extensions_directory
        with wrap_filesystem_errors(
            error_type=ExtensionDiscoveryFileSystemError,
            operation="recursively scan for extensions",
            path=directory,
        ):
            extension_directories = [
                manifest_path.parent
                for manifest_path in find_extension_manifests(directory=directory)
            ]
        for extension_directory in extension_directories:
            for hidden_manifest_path in find_hidden_extension_manifests(
                extension_directory=extension_directory
            ):
                self._logger.warning(
                    "Did not load the extension at '{}' because it is inside the "
                    "extension at '{}', and nothing inside an extension is loaded as an "
                    "extension of its own. Move it out of that directory to load it.",
                    str(hidden_manifest_path.parent),
                    str(extension_directory),
                )

        result = DiscoveryResult()
        for extension_directory in extension_directories:
            kind: ExtensionKind | None = None
            try:
                kind = self._find_kind_of_extension(directory=extension_directory)
                if kind.manifest_type in disabled_types:
                    result.disabled.append(extension_directory)
                    continue
                discovered = self._loaders[kind].discover_extension(
                    directory=extension_directory,
                    ignore_enabled_extension_flag=ignore_enabled,
                )
                if discovered is None:
                    result.disabled.append(extension_directory)
                else:
                    result.found.append(discovered)
            except (
                ExtensionLoadingError,
                ExtensionConfigurationError,
                ExtensionDependencyError,
            ) as exc:
                result.errored.append((extension_directory, exc))
            # Domain framework errors escape the Extension*Error hierarchy entirely,
            # so they need a separate clause to be collected rather than crashing
            # the batch load.
            except Exception as exc:
                if kind is not None and isinstance(exc, kind.framework_error):
                    result.errored.append((extension_directory, exc))
                    continue
                # Any other unexpected error is contained to its own extension so one
                # bad extension cannot abort loading the rest.
                result.errored.append(
                    (
                        extension_directory,
                        InternalExtensionError(
                            extension_directory=str(extension_directory),
                            internal_error_message=str(exc),
                        ),
                    )
                )
        return result

    @overload
    async def load_extension_from_directory[ExtensionT: ExtensionMetadata](
        self,
        directory: pathlib.Path,
        kind: ExtensionKind[ExtensionT],
        ignore_enabled: bool = False,
        timeout: float | None = 30,
    ) -> ExtensionT | None: ...

    @overload
    async def load_extension_from_directory(
        self,
        directory: pathlib.Path,
        kind: None = None,
        ignore_enabled: bool = False,
        timeout: float | None = 30,
    ) -> Any | None: ...

    @log_and_propagate_error_on_service_method
    async def load_extension_from_directory(
        self,
        directory: pathlib.Path,
        kind: ExtensionKind | None = None,
        ignore_enabled: bool = False,
        timeout: float | None = 30,
    ) -> Any | None:
        """Loads one extension from its root directory, and starts it if it autostarts.

        The extension is imported, registered (its label reserved, its kind's
        `on_register` run, then committed) and, if it is a runnable with `autostart`
        set (a plugin), started. A failed start does not undo the registration: the
        extension stays registered, `INITIALIZED` or `FATAL`, and the error is raised.

        Args:
            directory: The extension's root directory, with its `manifest.json`.
            kind: The kind the extension must be. When `None`, it is the `type` in the
                manifest. When given, the manifest's `type` must match it, and the
                result is typed as that kind's.
            ignore_enabled: When `True`, bypasses the `enabled` check of the manifest.
            timeout: The seconds to wait for the extension to start. `None` waits
                indefinitely.

        Returns:
            The loaded extension, or `None` if it is disabled and the enabled check is
            not overridden.

        Raises:
            ExtensionsServiceShuttingDownError: If shutdown has begun. If it began
                after the extension was registered, it stays registered, not started,
                for shutdown to tear down.
            InvalidExtensionManifestFileSchemaError: If the manifest has no `type` (or,
                for a `kind`, a `type` that is not that kind's) or does not follow the
                schema.
            ExtensionManifestFileNotFoundError: If `manifest.json` is missing.
            InvalidExtensionManifestFileJSONError: If `manifest.json` is not valid JSON.
            AgentHandlersServiceError: If handler registration fails or an agent
                template does not depend on the handler that owns its type.
            ExtensionLoadingError: A missing or incompatible dependency, duplicate
                label or other generic loading error.
            ExtensionsFrameworkError: Whatever the extension itself raises when it
                is imported, set up or started, as the kind reports it.
        """
        # Before anything is imported or instantiated, and for a disabled extension too.
        # `reserve` checks again, under the lock.
        self._registry.ensure_open()
        if kind is None:
            kind = self._find_kind_of_extension(directory=directory)
        loader = self._get_loader(kind)
        # It can have been loaded, or have failed to load, before its files changed.
        discovered = loader.discover_extension(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled,
            reimport=True,
        )
        if discovered is None:
            return None
        return await self._register_and_start(
            kind=kind,
            extension=discovered,
            create=functools.partial(loader.create_extension, discovered=discovered),
            timeout=timeout,
        )

    @log_and_propagate_error_on_service_method
    async def load_extension[ExtensionT: ExtensionMetadata](
        self,
        loaded: ExtensionT,
        kind: ExtensionKind[ExtensionT],
        timeout: float | None = 30,
    ) -> ExtensionT:
        """Loads an extension that is already instantiated, as `load_extension_from_directory` does.

        The extension is bound to the server's services, as one loaded from its
        directory is, unless services are already bound to it. It is then registered
        (its label reserved, its kind's `on_register` run, then committed) and, if it
        is a runnable with `autostart` set (a plugin), started. A failed start does not
        undo the registration.

        Args:
            loaded: The extension (a plugin, an event hook, an agent handler or a
                template).
            kind: Its kind.
            timeout: The seconds to wait for the extension to start. `None` waits
                indefinitely.

        Returns:
            The loaded extension.

        Raises:
            ExtensionsServiceShuttingDownError: If shutdown has begun.
            AgentHandlersServiceError: If handler registration fails or an agent
                template does not depend on the handler that owns its type.
            ExtensionLoadingError: A missing or incompatible dependency, duplicate
                label or ID, or other generic loading error.
            ExtensionsFrameworkError: Whatever the extension itself raises when it
                is set up or started, as the kind reports it.
        """
        self._registry.ensure_open()
        self._get_loader(kind)
        self._registry.ensure_not_registered(kind=kind, loaded=loaded)
        # Bound on the instance as the loader does, so other instances of the class are
        # left alone. Services a caller bound already (a test's fakes) are kept.
        if isinstance(loaded, ExtensionServicesMixin) and loaded._services is None:
            loaded._services = self._get_extension_services(loaded.label)
        return await self._register_and_start(
            kind=kind, extension=loaded, create=lambda: loaded, timeout=timeout
        )

    async def _register_and_start(
        self,
        kind: ExtensionKind,
        extension: Any,
        create: Callable[[], Any],
        timeout: float | None,
    ) -> Any:
        loaded = await self._register(kind=kind, extension=extension, create=create)
        await self._start_if_autostart(loaded=loaded, timeout=timeout)
        self._logger.info("Loaded {}: {}", kind.manifest_type, loaded)
        self._logger.debug("Loaded {}: {!r}", kind.manifest_type, loaded)
        return loaded

    # `extension` is what the label is reserved for: a `DiscoveredExtension`, or the
    # extension itself if the caller created it. `create` returns the extension.
    async def _register(
        self, kind: ExtensionKind, extension: Any, create: Callable[[], Any]
    ) -> Any:
        # Reserve, create and set up with the registry's lock released, then commit. The
        # extension is created only once its label is reserved, so the `__init__` of one
        # that is skipped never runs. Whatever goes wrong in between (an error, or the
        # caller being cancelled) gives the label back, so a failed load never leaves a
        # reservation behind.
        await self._registry.reserve(
            kind=kind,
            extension=extension,
            validate_dependencies=validate_extension_dependencies,
        )
        try:
            loaded = create()
            await kind.on_register(
                loaded,
                # The service starts the extension itself, after it is committed.
                {"logger": self._logger},
                registered=self._registry.get_extensions(kind),
            )
        except BaseException:
            # Nothing would answer its routes, and the next extension to take the label
            # would inherit them.
            self._app_service.discard_registrations(extension_label=extension.label)
            await self._registry.release(extension.label)
            raise
        try:
            await self._registry.commit(label=extension.label, loaded=loaded)
        except ExtensionsServiceShuttingDownError:
            # Shutdown began, and its wait for this load ran out or it carried on
            # regardless: it has not seen this extension, and will not tear it down. So
            # the load owns its cleanup. It is not started, it is torn down the way
            # shutdown would have, and the refusal goes back to the caller.
            self._logger.warning(
                "Shutdown began while {} was loading: tearing it down instead of "
                "registering it.",
                loaded,
            )
            # Nothing else will clean it up, so a cancelled load must not interrupt the
            # cleanup: it runs in its own task, and the reservation is released only
            # once it has finished. Cancelling the load cancels only the wait for it.
            await self._run_shutdown_cleanup(
                self._tear_down_refused_load(kind=kind, loaded=loaded),
                name=f"tear down refused load of {loaded.label}",
            )
            raise
        return loaded

    async def _run_shutdown_cleanup(
        self, cleanup: Awaitable[None], name: str, wait: bool = True
    ) -> None:
        # A cleanup only its caller will do, so cancelling the caller must not interrupt
        # it: it runs in its own task, which shutdown waits for. Cancelling the caller
        # cancels only its wait for it, and a caller already cancelled (`wait=False`)
        # does not wait at all.
        task = asyncio.ensure_future(cleanup)
        task.set_name(name)
        self._shutdown_cleanups.add(task)
        task.add_done_callback(self._shutdown_cleanups.discard)
        self._shutdown_cleanup_added.set()
        if wait:
            await asyncio.shield(task)

    async def _tear_down_refused_load(self, kind: ExtensionKind, loaded: Any) -> None:
        try:
            await self._shutdown_step(
                kind.on_shutdown,
                kind=kind,
                loaded=loaded,
                timeout=self._shutdown_timeout,
            )
        finally:
            await self._registry.release(loaded.label)

    async def _start_if_autostart(self, loaded: Any, timeout: float | None) -> None:
        if isinstance(loaded, RunnableLifeCycle) and getattr(
            loaded, "autostart", False
        ):
            await self._start(loaded=loaded, timeout=timeout)

    async def _start(self, loaded: Any, timeout: float | None) -> None:
        # Another task can unload the extension between it being committed and here. A
        # runnable that is no longer registered must not be started: nothing would stop
        # it.
        if not self._registry.is_registered(loaded):
            return
        # Shutdown's stop pass skips a runnable that has not started, so one started
        # after shutdown began would never be stopped.
        self._registry.ensure_open()
        try:
            await asyncio.wait_for(loaded.start(), timeout=timeout)
        except TimeoutError:
            raise loaded._runnable_life_cycle_exceptions.start(
                runnable_str=str(loaded),
                error_message=f"It did not start within {timeout:g} seconds.",
                detail={},
            ) from None

    @log_and_propagate_error_on_service_method
    async def unload_extension(
        self,
        label: str,
        force: bool = False,
        timeout: float | None = 5,
    ) -> Any:
        """Unloads an extension, stopping and tearing it down first.

        Args:
            label: The label of the extension.
            force: When `True`, a plugin is unloaded even if it does not stop or tear
                down cleanly, or is still starting when `timeout` runs out, and an
                event hook even if it does not tear down cleanly, or is still handling
                an event when `timeout` runs out. Either is cancelled first: a plugin's
                start or run, a hook's running handler (waited for up to `timeout` more, so a
                forced unload can take twice `timeout`). Templates and agent handlers
                ignore it.
            timeout: The seconds to wait for a plugin to finish starting, if it is
                starting, and then to stop and finish its run, or for an event hook's
                handlers that are running to finish (it is unsubscribed first). `None`
                waits for as long as it takes. Templates and agent handlers ignore it.

        Returns:
            The unloaded extension.

        Raises:
            ExtensionsServiceShuttingDownError: If shutdown has begun.
            ExtensionLabelNotFoundError: If no extension with the label is loaded.
            ExtensionHasDependentsError: If a loaded extension, or one being loaded,
                depends on it. Nothing is changed.
            ExtensionUnloadInProgressError: If it is already being unloaded.
            ExtensionStillStartingError: If it is a runnable that is still starting
                after `timeout` seconds and `force` is not set. Nothing is changed.
            ExtensionRequiresServerRestartError: If it registered HTTP routes or
                mounts. Nothing is changed.
            ExtensionUnloadingError: Whatever its kind refuses the unload with (a
                plugin that does not stop in time, that fails
                to tear down, an event hook still handling an event after `timeout`,
                ...). The extension stays loaded, and an event hook subscribed. A plugin
                that had already accepted the stop stays stopped.
        """
        kind, loaded = await self._registry.begin_unload(label)
        try:
            await self._wait_for_start_before_unload(
                loaded=loaded, force=force, timeout=timeout
            )
            # Routes cannot be detached from the running HTTP app.
            if self._app_service.has_registrations(extension_label=label):
                raise ExtensionRequiresServerRestartError(label=label)
            await kind.on_unregister(
                loaded,
                {"timeout": timeout, "force_unload": force, "logger": self._logger},
            )
        except BaseException as exc:
            if label not in self._left_to_unload:
                await self._registry.abort_unload(label)
                raise
            # Shutdown gave up waiting for this unload and left the extension to it, so
            # nothing else will clean it up, and restoring it on a closed registry
            # would leave it loaded for good. It is stopped (a refused or cancelled
            # unload leaves it as it was) and torn down as shutdown would have done,
            # then removed. A refusal still goes back to the caller once it is done; a
            # cancellation at once.
            self._logger.warning(
                "Unloading {} failed after shutdown left it to its unload: shutting it "
                "down instead.",
                loaded,
            )
            await self._run_shutdown_cleanup(
                self._shut_down_left_unload(kind=kind, loaded=loaded),
                name=f"shut down failed unload of {label}",
                wait=isinstance(exc, Exception),
            )
            raise
        await self._registry.finish_unload(label)
        self._logger.info("Unloaded {}: {}", kind.manifest_type, loaded)
        self._logger.debug("Unloaded {}: {!r}", kind.manifest_type, loaded)
        return loaded

    async def _shut_down_left_unload(self, kind: ExtensionKind, loaded: Any) -> None:
        try:
            if isinstance(loaded, RunnableLifeCycle):
                await self._stop_runnable(
                    runnable=loaded, timeout=self._shutdown_timeout
                )
            await self._shutdown_step(
                kind.on_shutdown,
                kind=kind,
                loaded=loaded,
                timeout=self._shutdown_timeout,
            )
        finally:
            await self._registry.discard(loaded.label)

    async def _wait_for_start_before_unload(
        self, loaded: Any, force: bool, timeout: float | None
    ) -> None:
        # A plugin is committed before it starts, so an unload can find one that is
        # still starting. Its kind only stops a plugin that is running, so unloading it
        # now would tear it down and remove it, and the start would then finish and
        # leave it running unregistered. Wait for the start first.
        if not isinstance(loaded, RunnableLifeCycle):
            return
        if not await self._wait_for_pending_start(runnable=loaded, timeout=timeout):
            return
        if not force:
            raise ExtensionStillStartingError(
                extension_str=str(loaded), timeout=timeout
            )
        if await self._cancel_pending_start(runnable=loaded, timeout=timeout):
            self._logger.warning(
                "{} was still starting after {} seconds and its start was cancelled.",
                loaded,
                timeout,
            )
        else:
            self._logger.warning(
                "{} was still starting {} seconds after its start was cancelled and is "
                "unloaded regardless.",
                loaded,
                timeout,
            )

    @log_and_propagate_error_on_service_method
    async def reload_extension(
        self,
        label: str,
        force: bool = False,
        unload_timeout: float | None = 5,
        load_timeout: float | None = 30,
        ignore_enabled: bool = False,
    ) -> Any | None:
        """Unloads an extension and loads it again from its root directory.

        It is refused, with nothing changed, while other extensions depend on it. If
        loading it again fails, it stays unloaded.

        Args:
            label: The label of the extension.
            force: As for `unload_extension`.
            unload_timeout: The `timeout` of the unload, as for `unload_extension`.
            load_timeout: The `timeout` of the load, as for
                `load_extension_from_directory`.
            ignore_enabled: When `True`, the extension loads again even if its manifest
                now marks it as disabled.

        Returns:
            The extension that was loaded, or `None` if it is now disabled and the
            enabled check is not overridden. Then it is left unloaded.

        Raises:
            ExtensionsServiceShuttingDownError: If shutdown has begun.
            Whatever `unload_extension` and `load_extension_from_directory` raise.
        """
        # Checked first, so a reload after shutdown is not mistaken for one of an
        # extension that is not loaded.
        self._registry.ensure_open()
        kind, loaded = self._registry.get_entry(label)
        directory = loaded.root_directory
        await self.unload_extension(label=label, force=force, timeout=unload_timeout)
        return await self.load_extension_from_directory(
            directory=directory,
            kind=kind,
            ignore_enabled=ignore_enabled,
            timeout=load_timeout,
        )

    @log_and_propagate_error_on_service_method
    async def load_framework_extensions(
        self,
        directory: pathlib.Path | None = None,
        ignore_enabled: bool = False,
        timeout: float | None = 30,
        disabled_types: Collection[ExtensionType] = (),
    ) -> None:
        """Discovers and loads every extension under a directory, in two stages.

        Every extension is discovered once and put in one dependency order across all
        kinds, so an extension of one kind can depend on one of another. Then:

        1. Each extension is registered, in order: its label reserved, the extension
           created, its kind's `on_register` run, then committed. One skipped before
           this is never created.
        2. Each runnable that has `autostart` set (a plugin) is started, in order. A
           plugin that fails to start stays registered, and so do the extensions that
           depend on it.

        Discovery errors, unresolved dependencies, dependency cycles, label conflicts
        and per-extension failures are logged rather than raised, so one bad
        extension does not abort loading the rest. An extension in a dependency cycle is
        skipped with the extensions that depend on it, and one whose dependency failed
        to register fails to register too. The HTTP routes and mounts of an extension
        that fails to register are dropped. A plugin that fails to start keeps its own.

        Args:
            directory: The directory to load from. Defaults to the framework extensions
                directory.
            ignore_enabled: When `True`, extensions are loaded even if disabled.
            timeout: The seconds to wait for each extension to start. `None` waits
                indefinitely.
            disabled_types: The extension types not to load, even if `ignore_enabled`
                is `True`. An extension that depends on one of them fails to load.

        Raises:
            ExtensionsServiceShuttingDownError: If shutdown has begun, before or
                during the load. The extensions loaded until then stay loaded, for
                shutdown to tear down.
            ExtensionDiscoveryFileSystemError: If the initial recursive scan of the
                directory fails at the filesystem level.
        """
        # Refused as a whole, not logged as one failure per extension.
        self._registry.ensure_open()
        self._logger.info("Loading framework extensions...")
        if disabled_types:
            self._logger.warning(
                "Extensions of these types are disabled and will not be loaded: {}",
                ", ".join(sorted(disabled_types)),
            )
        discovered = self.discover_extensions(
            directory=directory,
            ignore_enabled=ignore_enabled,
            disabled_types=disabled_types,
        )
        for path in discovered.disabled:
            self._logger.info(
                "- Skipped loading extension from '{}' because it was disabled",
                str(path),
            )
        for _, error in discovered.errored:
            self._logger.error("- {}", str(error))

        ordered, unresolved = resolve_extension_load_order(
            extensions=discovered.found,
            already_loaded_extensions=self._registry.get_extensions(),
            # Independent extensions load in the order of the kinds.
            get_priority=lambda extension: self._kind_priorities[extension.kind],
        )
        for _, error in unresolved:
            self._logger.error("- {}", error)

        # Stage 1: register in dependency order.
        registered: list[tuple[ExtensionKind, Any]] = []
        for extension in ordered:
            kind = extension.kind
            try:
                loaded = await self._register(
                    kind=kind,
                    extension=extension,
                    create=functools.partial(
                        self._loaders[kind].create_extension, discovered=extension
                    ),
                )
            except ExtensionsServiceShuttingDownError:
                # Shutdown began during the batch: nothing more may load, so this is
                # not one extension failing to load but the batch being refused.
                raise
            except Exception as exc:
                self._log_startup_failure(kind=kind, extension=extension, exc=exc)
                continue
            registered.append((kind, loaded))
            self._logger.success("- Loaded {}: {}", kind.manifest_type, loaded)
            self._logger.debug("- Loaded {}: {!r}", kind.manifest_type, loaded)

        # Stage 2: start, in the same order, what has to run. Everything is registered
        # by now, so a runnable can depend on any extension having been set up.
        started = 0
        for kind, loaded in registered:
            if not (
                isinstance(loaded, RunnableLifeCycle)
                and getattr(loaded, "autostart", False)
            ):
                continue
            try:
                await self._start(loaded=loaded, timeout=timeout)
            except ExtensionsServiceShuttingDownError:
                # As in Stage 1: the batch is refused, and what it registered is left
                # for shutdown to tear down.
                raise
            except Exception as exc:
                self._log_startup_failure(
                    kind=kind, extension=loaded, exc=exc, action="start"
                )
                continue
            started += 1
            self._logger.success("- Started {}: {}", kind.manifest_type, loaded)

        self._logger.info(
            "Loaded framework extensions from '{}' ({} extension(s) registered, "
            "{} started, {} skipped, {} failed to load)",
            str(directory or self._extensions_directory),
            len(registered),
            started,
            len(discovered.disabled),
            len(discovered.errored) + len(unresolved) + len(ordered) - len(registered),
        )

    def _log_startup_failure(
        self,
        kind: ExtensionKind,
        extension: Any,
        exc: Exception,
        action: str = "load",
    ) -> None:
        if is_domain_error(exc):
            self._logger.error("- {}", str(exc))
        else:
            self._logger.error(
                "- Failed to {} the {} {}. An unhandled exception occurred: {}: {}",
                action,
                kind.manifest_type,
                extension,
                type(exc).__name__,
                str(exc),
            )

    async def shutdown_framework_extensions(
        self,
        timeout: float = 5,
        before_teardown: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Stops and tears down every loaded extension, never one before what depends on it.

        Never raises: what fails is logged and the shutdown goes on. The steps:

        1. The registry is closed: from now on every load, unload and reload, and every
           start of a plugin through the plugins service, is refused with
           `ExtensionsServiceShuttingDownError`. Loads and unloads already under
           way are waited for, up to `timeout` seconds, so that nothing is torn down
           under a load that is about to commit. A load that settles after the registry
           closed is refused its commit, and tears itself down (see `_register`), and an
           unload that does not finish in time is logged and left out of what follows:
           its unload tears its extension down, and if that unload is then refused or
           cancelled, it stops the extension and tears it down as shutdown would have
           (see `unload_extension`). Shutdown does not wait for such an unload before
           tearing down what its extension depends on: it already outlasted `timeout`.
        2. Every runnable is stopped, last loaded first, so a running extension never
           sees one it depends on go away. One that does not stop within `timeout`,
           or refuses to, is cancelled. Nothing is torn down yet, so a runnable never
           sees another torn down while it runs.
        3. Every extension is torn down, never before one that depends on it,
           whatever their kinds. Otherwise the kinds go in the reverse of their
           priority (plugins, event hooks, agent templates, agent handlers, listener
           templates). An event hook still receives events from plugins during teardown.
           Within a kind the last loaded goes first. Before each,
           `before_teardown` runs, then `ExtensionKind.on_shutdown`, and the extension
           is removed. An event hook is unsubscribed, and its handlers that are running
           waited for, before it tears down, so no event reaches it once its teardown
           has begun, including one emitted by an extension torn down before it.

        4. The extensions of loads that were refused their commit, and of unloads left
           alone that then failed (step 1), that are still being torn down are waited
           for, up to twice `timeout` seconds.

        Args:
            timeout: The seconds to wait for a load or unload under way to finish, for
                a runnable that is still starting to finish starting, so that it can be
                stopped, and for an event hook's running handlers to finish before it
                tears down. A runnable still starting after that is left as it is, and
                an event hook's handler still running is cancelled and waited for up
                to `timeout` more, then the hook is torn down regardless. A runnable
                that does not stop within `timeout`, or refuses to, is cancelled and
                waited for up to `timeout` more. So a hook or a runnable, and the
                cleanup of a refused load or of a failed unload left to itself, can
                take twice `timeout`.
            before_teardown: Awaited before each extension is torn down, if given, for
                what must happen once the extensions torn down before it have gone
                (waiting for the events that tearing them down emitted, so it still
                receives them, for example). It should return at once when there is
                nothing to wait for.
        """
        self._logger.info("Shutting down framework extensions...")
        self._shutdown_timeout = timeout
        await self._registry.close()
        await self._wait_for_loads_and_unloads(timeout=timeout)
        # An unload that did not finish in time owns the cleanup of its extension: tearing
        # it down here as well would run its teardown twice, at the same time.
        # Read right after the wait, with nothing awaited in between, so an unload is
        # either settled here (and torn down below if it was refused) or left to its
        # unload, which then knows it.
        unloading = self._registry.get_unloading_labels()
        self._left_to_unload = unloading
        for label in unloading:
            self._logger.warning(
                "  - {} is still being unloaded: its unload tears it down, shutdown "
                "leaves it alone.",
                label,
            )
        entries = [
            entry
            for entry in reversed(self._registry.get_entries())
            if entry[1].label not in unloading
        ]

        self._logger.info("Stopping all running extensions...")
        for _, loaded in entries:
            if isinstance(loaded, RunnableLifeCycle):
                await self._stop_runnable(runnable=loaded, timeout=timeout)

        self._logger.info("Tearing down all extensions...")
        for kind, loaded in self._teardown_order(entries):
            if before_teardown is not None:
                try:
                    await before_teardown()
                except Exception as exc:
                    self._logger.opt(exception=exc).error(
                        "Failed to complete the work before tearing down extensions."
                    )
            await self._shutdown_step(
                kind.on_shutdown, kind=kind, loaded=loaded, timeout=timeout
            )
            await self._registry.discard(loaded.label)
        # A load refused its commit, and an unload left alone that then failed, tear
        # their extension down in their own task, which can outlast the waits above.
        # Wait for the ones running now, so the server does not move on (stopping the
        # database, say) under them. An event hook's cleanup can wait `timeout` for its
        # handler and `timeout` more after cancelling it, so wait up to twice `timeout`
        # from here to cover a cleanup that started late. One that starts later than
        # that, by a load or unload that outlasted the waits, is still left to finish
        # alone.
        # A cleanup that starts during the wait is waited for too, for the same time
        # from when it started.
        await self._wait_for_shutdown_cleanups(cleanup_timeout=timeout * 2)
        self._logger.info("Framework extensions shut down")

    async def _wait_for_shutdown_cleanups(self, cleanup_timeout: float) -> None:
        # Each cleanup gets `cleanup_timeout` from when this wait first sees it, so a
        # late one does not extend the wait for those that already had theirs.
        loop = asyncio.get_running_loop()
        deadlines: dict[asyncio.Task, float] = {}
        while self._shutdown_cleanups:
            current = set(self._shutdown_cleanups)
            for task in current:
                deadlines.setdefault(task, loop.time() + cleanup_timeout)
            remaining = max(deadlines[task] for task in current) - loop.time()
            if remaining <= 0:
                self._logger.warning(
                    "  - {} refused load(s) or failed unload(s) still tearing down after "
                    "{} seconds.",
                    len(current),
                    cleanup_timeout,
                )
                return
            self._shutdown_cleanup_added.clear()
            added = asyncio.ensure_future(self._shutdown_cleanup_added.wait())
            try:
                await asyncio.wait(
                    {*current, added},
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                added.cancel()

    def _teardown_order(
        self, entries: list[tuple[ExtensionKind, Any]]
    ) -> list[tuple[ExtensionKind, Any]]:
        # An extension is torn down only once nothing left to tear down depends on it.
        # Among those that are free, the kinds go in the reverse of their priority
        # (plugins, event hooks, agent templates, agent handlers, listener templates),
        # so an event hook still receives the events plugins emit during teardown.
        # Within a kind, last loaded first. `entries` is in reverse load order.
        remaining = list(entries)
        ordered: list[tuple[ExtensionKind, Any]] = []
        while remaining:
            labels = {loaded.label for _, loaded in remaining}
            depended_on = {
                dependency.name
                for _, loaded in remaining
                for dependency in loaded.extension_dependencies
                if dependency.name in labels
            }
            free = [
                entry for entry in remaining if entry[1].label not in depended_on
            ] or remaining  # Not possible for committed extensions; never loop forever.
            entry = max(
                free,
                key=lambda entry: (
                    self._kind_priorities[entry[0]],
                    -remaining.index(entry),
                ),
            )
            remaining.remove(entry)
            ordered.append(entry)
        return ordered

    async def _shutdown_step(
        self,
        step: Callable[[Any, dict], Awaitable[None]],
        kind: ExtensionKind,
        loaded: Any,
        timeout: float = 5,
    ) -> None:
        try:
            await step(loaded, {"logger": self._logger, "timeout": timeout})
        except Exception as exc:
            # The steps are not meant to raise. A kind that does must not stop the
            # others from being torn down.
            self._logger.error(
                "  - Failed to tear down {} {} due to error: {}",
                kind.manifest_type,
                loaded,
                exc,
            )

    async def _wait_for_loads_and_unloads(self, timeout: float) -> None:
        # The registry is closed, so what is in flight can only finish. The lock is not
        # held while waiting.
        try:
            async with asyncio.timeout(timeout):
                await self._registry.wait_until_settled()
        except TimeoutError:
            self._logger.warning(
                "  - Still loading or unloading after {} seconds: {}. Shutting down "
                "without waiting for them.",
                timeout,
                ", ".join(self._registry.get_unsettled_labels()),
            )

    async def _stop_runnable(self, runnable: RunnableLifeCycle, timeout: float) -> None:
        if await self._wait_for_pending_start(runnable=runnable, timeout=timeout):
            if await self._cancel_pending_start(runnable=runnable, timeout=timeout):
                self._logger.warning(
                    "  - {} was still starting after {} seconds and its start was "
                    "cancelled.",
                    runnable,
                    timeout,
                )
            else:
                self._logger.error(
                    "  - {} was still starting {} seconds after its start was cancelled.",
                    runnable,
                    timeout,
                )
        # One stopped just before shutdown can still be finishing its run.
        if (
            runnable.status.state != State.RUNNING
            and runnable._runtime_loop_task is None
        ):
            self._logger.info(
                "  - {} is not running, skipped stop procedure.",
                runnable,
            )
            return

        async def stop_and_wait() -> None:
            if runnable.status.state == State.RUNNING:
                await runnable.stop()
            await runnable.wait_until_stopped()

        async def cancel_and_wait() -> None:
            if runnable.status.state == State.RUNNING:
                # Its stop timed out in, or was refused by, `on_stopped`.
                self._logger.warning("  - Cancelling {}.", runnable)
                await runnable.cancel()
                self._logger.warning("  - Cancelled: {}.", runnable)
            elif (
                runnable.status.state == State.STOPPING
                and runnable._runtime_loop_task is not None
            ):
                # Its `on_stopped` ignored its cancellation, so its stop never ends and
                # holds the lock that `cancel` needs.
                runnable._runtime_loop_task.cancel()
                await runnable.wait_until_stopped()
                self._logger.warning(
                    "  - Cancelled the run of {}, whose stop did not end.", runnable
                )
            elif await runnable._cancel_run_still_draining():
                # Its stop was committed, or went FATAL, but its run goes on.
                self._logger.warning(
                    "  - Cancelled the run of {}, which went on after it was stopped.",
                    runnable,
                )

        # Bounded, and a runnable that refuses to stop or does not stop in time is
        # cancelled, so it is never torn down while it still runs: shutdown kills the
        # work before reclaiming what it uses, as a forced unload does.
        try:
            await run_with_time_limit(coroutine=stop_and_wait(), timeout=timeout)
            self._logger.success("  - Stopped: {}.", runnable)
            return
        except TaskInterruptedError:
            self._logger.warning(
                "  - {} did not stop within {} seconds.", runnable, timeout
            )
        except Exception as exc:
            self._logger.error(
                "  - Failed to stop {} due to error: {}",
                runnable,
                exc,
            )
        try:
            await run_with_time_limit(coroutine=cancel_and_wait(), timeout=timeout)
        except TaskInterruptedError:
            self._logger.error(
                "  - {} was still running {} seconds after it was cancelled.",
                runnable,
                timeout,
            )
        except Exception as exc:
            self._logger.error(
                "  - Failed to cancel {} due to error: {}",
                runnable,
                exc,
            )

    async def _wait_for_pending_start(
        self, runnable: RunnableLifeCycle, timeout: float | None
    ) -> bool:
        # A runnable that is still starting (its `on_started` is running, or its run
        # loop has not reached RUNNING yet) cannot be stopped. Wait for the start to
        # finish, so that it is stopped like any running runnable, but not forever.
        # Returns whether it is still starting when the wait gives up.
        if runnable.status.state is not State.STARTED:
            return False
        try:
            async with asyncio.timeout(timeout):
                await runnable.wait_until_started()
        except TimeoutError:
            return True
        return False

    # Returns whether the start ended.
    async def _cancel_pending_start(
        self, runnable: RunnableLifeCycle, timeout: float | None
    ) -> bool:
        try:
            async with asyncio.timeout(timeout):
                await runnable._cancel_pending_start()
        except TimeoutError:
            return False
        return True

    @log_and_propagate_error_on_service_method
    def get_extension_by_label(self, label: str) -> Any:
        """Returns the loaded extension with a label, of whatever kind.

        Raises:
            ExtensionLabelNotFoundError: If no extension with the label is loaded.
        """
        return self._registry.get_entry(label)[1]

    @overload
    def get_extensions[ExtensionT: ExtensionMetadata](
        self, kind: ExtensionKind[ExtensionT]
    ) -> list[ExtensionT]: ...

    @overload
    def get_extensions(self, kind: None = None) -> list[Any]: ...

    def get_extensions(self, kind: ExtensionKind | None = None) -> list[Any]:
        """Returns the loaded extensions of a kind, or of every kind, in load order."""
        if kind is not None:
            self._get_loader(kind)
        return self._registry.get_extensions(kind)

    def get_dependents(self, label: str) -> list[Any]:
        """Returns the loaded extensions that depend on a label, in load order.

        Raises:
            ExtensionLabelNotFoundError: If no extension with the label is loaded.
        """
        self._registry.get_entry(label)
        return self._registry.get_dependents(label)
