import pathlib

from loguru import logger

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.service_exceptions.paths_service_exceptions import (
    ConsortiumDirectoryFileSystemError,
    ConsortiumReleaseFileSystemError,
)
from consortium.framework.services.paths_service import (
    PathsServiceProtocol,
)
from consortium.server.utils.filesystem_utils import wrap_filesystem_errors

# Startup needs the default config file path *before* logging is configured, because
# that file holds the logging configuration. Constructing `PathsService` logs
# "Started Paths Service", and before logging is configured that line goes through
# loguru's default handler: printed unformatted to stderr on every server start,
# whatever level the logging config sets. So the paths startup needs are plain module
# values here that log nothing. `start_server.py` and `server_config.py` use them
# directly, and `PathsService` builds its own attributes from them, so every path is
# still defined in this one module.
SERVER_CONFIG_FILE_NAME = "server_config.yaml"


def resolve_consortium_root() -> pathlib.Path:
    # This module is consortium/server/services/paths_service.py, so the project root is
    # three levels up. A function rather than a constant on purpose: `resolve()` can
    # raise `OSError` (for example on some platforms if the current working directory no
    # longer exists). As a function that happens when it is called, where the caller can
    # handle it, instead of as soon as anyone imports this module.
    return pathlib.Path(__file__).resolve().parents[3]


def default_server_data_directory() -> pathlib.Path:
    # A function for the same reason as `resolve_consortium_root`.
    return resolve_consortium_root() / "data" / "server"


class PathsService(PathsServiceProtocol):
    def __init__(
        self,
        server_data_directory: pathlib.Path | None = None,
        server_config_yaml_file: pathlib.Path | None = None,
    ) -> None:
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

        # Resolving the root can raise `OSError` (see `resolve_consortium_root`), so it
        # is wrapped like every other filesystem touch in this service. There is no
        # dedicated error type for this one path since it is not one of the three
        # preflight-validated files, so it is reported through the directory error type,
        # the closest available "cannot establish a filesystem location" type.
        with wrap_filesystem_errors(
            error_type=ConsortiumDirectoryFileSystemError,
            operation="resolve the consortium root directory",
            path=str(pathlib.Path(__file__)),
        ):
            self.consortium_root: pathlib.Path = resolve_consortium_root()
            self.server_data_directory: pathlib.Path = (
                server_data_directory
                if server_data_directory is not None
                else default_server_data_directory()
            )

        # Data file paths
        self.release_json_file: pathlib.Path = (
            self.consortium_root / "data" / "release.json"
        )
        # Not preflight-validated here: start_server.py reads the config file before
        # this service exists, through the module-level names above (see the comment at
        # the top of this module for why). Kept as an attribute regardless so plugins
        # and extensions have a single place to resolve it.
        self.server_config_yaml_file: pathlib.Path = (
            server_config_yaml_file.absolute()
            if server_config_yaml_file is not None
            else self.server_data_directory / SERVER_CONFIG_FILE_NAME
        )

        # Data directory paths
        self.server_logs_directory: pathlib.Path = self.server_data_directory / "logs"
        self.assets_directory: pathlib.Path = self.server_data_directory / "assets"
        self.artifacts_directory: pathlib.Path = (
            self.server_data_directory / "artifacts"
        )
        self.payloads_directory: pathlib.Path = self.server_data_directory / "payloads"

        # Extension directory path
        self.extensions_directory: pathlib.Path = (
            self.consortium_root / "consortium" / "extensions"
        )

        # Construction is deliberately side-effect free beyond resolving paths.
        # `_run_preflight_path_validations` is called during server bootstrap instead
        # (see `build_server_services`), not here, so constructing `PathsService()`
        # never aborts the process before startup checks run.
        self._logger.debug("Started {}", self)

    def __str__(self):
        return "Paths Service"

    def __repr__(self):
        return "PathsService()"

    def _run_preflight_path_validations(self) -> None:
        # Consolidates startup path validation into a single call site so the server
        # checks required files before reading release metadata.
        self._validate_required_files_exist()
        self._auto_create_missing_directories()

    def _validate_required_files_exist(self) -> None:
        self._validate_file_exists(
            path=self.release_json_file,
            error_type=ConsortiumReleaseFileSystemError,
        )

    @staticmethod
    def _validate_file_exists(
        path: pathlib.Path,
        error_type: type[ConsortiumReleaseFileSystemError],
    ) -> None:
        with wrap_filesystem_errors(
            error_type=error_type,
            operation="confirm the file exists",
            path=path,
        ):
            path_exists = path.exists()
            path_is_a_file = path.is_file() if path_exists else False

        if not path_exists:
            raise error_type(
                operation="confirm the file exists",
                path=str(path),
                underlying_error="No file exists at this path.",
            )
        if not path_is_a_file:
            raise error_type(
                operation="confirm the file exists",
                path=str(path),
                underlying_error=(
                    "The path points to an existing directory where a file was "
                    "expected."
                ),
            )

    def _auto_create_missing_directories(self) -> None:
        expected_directories = [
            self.server_logs_directory,
            self.extensions_directory,
            self.assets_directory,
            self.artifacts_directory,
            self.payloads_directory,
        ]
        for directory in expected_directories:
            with wrap_filesystem_errors(
                error_type=ConsortiumDirectoryFileSystemError,
                operation="confirm or create the expected directory",
                path=directory,
            ):
                directory_exists = directory.exists()
                directory_is_a_directory = (
                    directory.is_dir() if directory_exists else False
                )

                if not directory_exists:
                    directory.mkdir(parents=True, exist_ok=True)
                    self._logger.debug(
                        "Automatically created missing directory {}", directory
                    )
                    continue

            if not directory_is_a_directory:
                raise ConsortiumDirectoryFileSystemError(
                    operation="confirm or create the expected directory",
                    path=str(directory),
                    underlying_error=(
                        "The path points to an existing file where a directory was "
                        "expected."
                    ),
                )
