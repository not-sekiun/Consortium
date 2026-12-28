from __future__ import annotations

import asyncio
import pathlib
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from consortium.server.models.server_models import ServerConfigModel
    from consortium.server.server_services import ServerServices
    from consortium.server.services.logging_service import LoggingService
    from consortium.server.services.paths_service import PathsService


class CLIContext:
    """Lazy services for a CLI process that owns its Loguru configuration.

    Service construction replaces process log sinks with optional stderr debug
    logging. The database is opened only by `open_database`, which refuses a
    throwaway in-memory database. Database use must happen inside one event loop
    that also calls `aclose()` (for example through `async with context`), so the
    engine is disposed on the loop that created it.
    """

    def __init__(
        self,
        server_data_directory: pathlib.Path | None = None,
        verbose: bool = False,
        server_config_path: pathlib.Path | str | None = None,
    ) -> None:
        self._server_data_directory = server_data_directory
        self._verbose = verbose
        self._server_config_path = (
            None if server_config_path is None else pathlib.Path(server_config_path)
        )
        self._paths_service: PathsService | None = None
        self._server_config: ServerConfigModel | None = None
        self._server_services: ServerServices | None = None
        self._database_open = False
        self._logging_configured = False

    def __enter__(self) -> CLIContext:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    async def __aenter__(self) -> CLIContext:
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.aclose()

    @property
    def paths_service(self) -> PathsService:
        if self._paths_service is None:
            from consortium.server.services.logging_service import LoggingService
            from consortium.server.services.paths_service import PathsService

            self._configure_logging()
            self._paths_service = PathsService(
                server_data_directory=self._server_data_directory,
                server_config_yaml_file=self._server_config_path,
            )
            # Added after construction so --verbose shows what the command does, not
            # the "Started Paths Service" startup line.
            self._add_verbose_sink(logging_service=LoggingService())
        return self._paths_service

    def load_server_config(self) -> ServerConfigModel:
        """Loads the server configuration the way `consortium server` does.

        A missing default file yields default values (so only the environment can
        supply a database); a missing explicitly requested file is an error. It is loaded
        once, so a command that opens the database again after asking for confirmation
        cannot end up in another one.
        """
        if self._server_config is not None:
            return self._server_config
        from consortium.cli.output import CLIUsageError
        from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
            ServerConfigLoadError,
        )
        from consortium.server.server_config import load_server_config
        from consortium.server.services.paths_service import (
            SERVER_CONFIG_FILE_NAME,
            default_server_data_directory,
        )

        # The default path comes from the paths_service module's plain values, the same
        # way start_server.py gets it, not from `self.paths_service`. Config loading runs
        # before `build_server_services`, which constructs its own `PathsService`;
        # building one here as well would create a second instance and remove the log
        # sinks early.
        server_data_directory = (
            self._server_data_directory
            if self._server_data_directory is not None
            else default_server_data_directory()
        )
        try:
            self._server_config = load_server_config(
                self._server_config_path
                or server_data_directory / SERVER_CONFIG_FILE_NAME,
                missing_ok=self._server_config_path is None,
            ).server
        except ServerConfigLoadError as exc:
            raise CLIUsageError(exc.message) from None
        return self._server_config

    def get_server_services(self) -> ServerServices:
        if self._server_services is None:
            from consortium.server.models.logging_models import LoggingConfigModel
            from consortium.server.server_services import build_server_services

            server_config = self.load_server_config()
            self._configure_logging()
            services = build_server_services(
                server_config=server_config,
                logging_config=LoggingConfigModel(level="CRITICAL"),
                log_color=False,
                server_data_directory=self._server_data_directory,
                server_config_yaml_file=self._server_config_path,
            )
            # Never keep the server's stdout or file sinks: stdout is reserved for the
            # command's primary output.
            services.logging.remove_all_sinks()
            # Constructing LoggingService calls logger.remove(), which wipes the
            # --verbose sink along with every other sink, so add it back here. The
            # services' "Started ... Service" lines were logged before this point and
            # so stay out of --verbose output, which is intended: it shows what the
            # command does, not startup chatter.
            self._add_verbose_sink(logging_service=services.logging)
            self._server_services = services
        return self._server_services

    async def open_database(self) -> ServerServices:
        """Starts the database, refusing an in-memory one, and returns services.

        Raises:
            PersistentDatabaseUnavailableError: If no persistent database is usable.
        """
        services = self.get_server_services()
        if not self._database_open:
            await services.database.start(require_persistent=True)
            self._database_open = True
        return services

    def close(self) -> None:
        if self._database_open:
            # Async callers must await aclose() on their owning event loop.
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(self.aclose())
            else:
                raise RuntimeError(
                    "Use await ctx.aclose() inside an active event loop."
                )
        else:
            self._server_services = None
            self._close_logging()

    async def aclose(self) -> None:
        try:
            if self._database_open and self._server_services is not None:
                await self._server_services.database.stop()
        finally:
            self._database_open = False
            self._server_services = None
            self._close_logging()

    def _configure_logging(self) -> None:
        # A CLI process owns its loguru sinks. Remove every existing sink, including
        # loguru's default stderr handler, so a run is silent by default; only
        # --verbose adds diagnostics, and always to stderr, never stdout.
        if self._logging_configured:
            return
        from loguru import logger

        logger.remove()
        self._logging_configured = True

    def _add_verbose_sink(self, logging_service: LoggingService) -> None:
        if not self._verbose:
            return
        # Not `logger.add`: the service escapes what others wrote, and keeps the values of
        # variables, such as the password of an account being created, out of tracebacks.
        logging_service.add_sink(sink=sys.stderr, level="DEBUG", label="verbose")

    def _close_logging(self) -> None:
        if self._logging_configured:
            from loguru import logger

            logger.remove()
            self._logging_configured = False
