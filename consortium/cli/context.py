from __future__ import annotations

import asyncio
import pathlib
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from consortium.server.server_services import ServerServices
    from consortium.server.services.paths_service import PathsService


class CLIContext:
    """Lazy services for a CLI process that owns its Loguru configuration.

    Service construction replaces process log sinks with optional stderr debug
    logging. Use aclose() when disposing from an active event loop.
    """

    def __init__(
        self,
        server_data_directory: pathlib.Path | None = None,
        verbose: bool = False,
    ) -> None:
        self._server_data_directory = server_data_directory
        self._verbose = verbose
        self._paths_service: PathsService | None = None
        self._server_services: ServerServices | None = None
        self._database_engine: AsyncEngine | None = None
        self._logging_configured = False

    def __enter__(self) -> CLIContext:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    @property
    def paths_service(self) -> PathsService:
        if self._paths_service is None:
            from consortium.server.services.paths_service import PathsService

            self._paths_service = PathsService(
                server_data_directory=self._server_data_directory,
            )
        return self._paths_service

    def get_server_services(self) -> ServerServices:
        if self._server_services is None:
            from loguru import logger
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.pool import StaticPool

            from consortium.server.server_services import build_server_services
            from consortium.server.services.logging_service import LoggingService

            # CLI runs own their logging configuration; never configure server files.
            logging_service = LoggingService()
            self._logging_configured = True
            if self._verbose:
                logger.add(sys.stderr, level="DEBUG")
            self._database_engine = create_async_engine(
                "sqlite+aiosqlite:///:memory:",
                poolclass=StaticPool,
                connect_args={"check_same_thread": False},
            )
            self._server_services = build_server_services(
                logging_service=logging_service,
                paths_service=self.paths_service,
                database_engine=self._database_engine,
            )
        return self._server_services

    def close(self) -> None:
        if self._database_engine is not None:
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
            self._close_logging()

    async def aclose(self) -> None:
        try:
            if self._database_engine is not None:
                await self._database_engine.dispose()
        finally:
            self._database_engine = None
            self._server_services = None
            self._close_logging()

    def _close_logging(self) -> None:
        if self._logging_configured:
            from loguru import logger

            logger.remove()
            self._logging_configured = False
