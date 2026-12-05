from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from consortium.server.models.server_models import ServerConfigModel
    from consortium.server.server_services import ServerServices
    from consortium.server.services.paths_service import PathsService


class CLIContext:
    """Lazy services for a CLI process that owns its Loguru configuration.

    Service construction replaces process log sinks with optional stderr debug
    logging. The database is opened only by `open_database`, which refuses to fall back
    to a throwaway in-memory database. Database use must happen inside one event loop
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
            from loguru import logger

            from consortium.server.services.paths_service import PathsService

            if not self._logging_configured:
                logger.remove()
                self._logging_configured = True
            self._paths_service = PathsService(
                server_data_directory=self._server_data_directory,
            )
        return self._paths_service

    def load_server_config(self) -> ServerConfigModel:
        """Loads the server configuration the way `consortium server` does.

        A missing default file yields default values (so only the environment can
        supply a database); a missing explicitly requested file is an error.
        """
        from pydantic import ValidationError

        from consortium.cli.output import CLIUsageError
        from consortium.server.models.server_models import ServerConfigModel
        from consortium.server.utils import format_validation_error

        explicit = self._server_config_path is not None
        path = self._server_config_path
        if path is None:
            server_data_directory = (
                self._server_data_directory
                if self._server_data_directory is not None
                else pathlib.Path(__file__).resolve().parents[2] / "data" / "server"
            )
            path = server_data_directory / "server_config.json"
        json_data: dict = {}
        try:
            with open(path, encoding="utf-8") as file:
                json_data = json.load(file)
        except FileNotFoundError:
            if explicit:
                raise CLIUsageError(
                    f"Server configuration file '{path}' does not exist."
                ) from None
        except (OSError, json.JSONDecodeError) as exc:
            raise CLIUsageError(
                f"Could not read server configuration file '{path}': {exc}"
            ) from None
        if not isinstance(json_data, dict):
            raise CLIUsageError(
                f"Server configuration file '{path}' must contain a JSON object."
            )
        database_url = os.environ.get("CONSORTIUM_DATABASE_URL") or json_data.get(
            "database", None
        )
        try:
            return ServerConfigModel(
                local_host=json_data.get("local_host", "0.0.0.0"),
                local_port=json_data.get("local_port", 9999),
                remote_host_whitelist=json_data.get("remote_host_whitelist", []),
                remote_host_blacklist=json_data.get("remote_host_blacklist", []),
                server_header=json_data.get("server_header", None),
                ssl_keyfile=json_data.get("ssl_keyfile", None),
                ssl_certfile=json_data.get("ssl_certfile", None),
                database=database_url,
            )
        except ValidationError as exc:
            raise CLIUsageError(
                f"Server configuration file '{path}' is invalid:\n"
                f"{format_validation_error(exc)}"
            ) from None

    def get_server_services(self) -> ServerServices:
        if self._server_services is None:
            from loguru import logger

            from consortium.server.models.logging_models import LoggingConfigModel
            from consortium.server.server_services import build_server_services

            server_config = self.load_server_config()
            # CLI runs own their logging configuration; never configure server files.
            self._logging_configured = True
            services = build_server_services(
                server_config=server_config,
                logging_config=LoggingConfigModel(level="CRITICAL", colorize=False),
                server_data_directory=self._server_data_directory,
            )
            logging_service = services.logging_service
            if logging_service is not None:
                for sink in logging_service.get_all_sinks():
                    logging_service.remove_sink(label=sink.label)
            if self._verbose:
                logger.add(sys.stderr, level="DEBUG")
            self._server_services = services
        return self._server_services

    async def open_database(self) -> ServerServices:
        """Starts the database strictly (no in-memory fallback) and returns services.

        Raises:
            PersistentDatabaseUnavailableError: If no persistent database is usable.
        """
        services = self.get_server_services()
        if not self._database_open:
            await services.database_service.start(allow_in_memory_fallback=False)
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
                await self._server_services.database_service.stop()
        finally:
            self._database_open = False
            self._server_services = None
            self._close_logging()

    def _close_logging(self) -> None:
        if self._logging_configured:
            from loguru import logger

            logger.remove()
            self._logging_configured = False
