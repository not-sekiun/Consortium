import pathlib

from loguru import logger

from consortium.server.exceptions.service_exceptions.paths_service_exceptions import (
    ConsortiumDirectoryFileSystemError,
    ConsortiumReleaseFileSystemError,
    ConsortiumRolePermissionsFileSystemError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.utils import wrap_filesystem_errors

# Startup needs the default config file paths *before* logging is configured, because
# the logging configuration is one of those files. Constructing `PathsService` logs
# "Started Paths Service", and before logging is configured that line goes through
# loguru's default handler: printed unformatted to stderr on every server start,
# whatever level the logging config sets. So the paths startup needs are plain module
# values here that log nothing. `start_server.py` and `server_config.py` use them
# directly, and `PathsService` builds its own attributes from them, so every path is
# still defined in this one module.
SERVER_CONFIG_FILE_NAME = "server_config.json"
LOGGING_CONFIG_FILE_NAME = "logging_config.json"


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


class PathsService:
    """Central registry of the filesystem paths the server depends on.

    Resolves and holds every well-known file and directory path relative to the
    consortium project root, so that other services resolve paths through this single
    service rather than recomputing them. Construction only resolves paths, it performs
    no filesystem validation. Call `_run_preflight_path_validations` once, at server
    boot, to validate that the required files exist and to auto-create any missing
    expected directories, aborting server startup if a path is in an unrecoverable
    status.

    Attributes:
        consortium_root: The project root directory, resolved as the ancestor three
            levels above this service's module file.
        server_data_directory: The directory holding mutable server state (config,
            accounts, permissions, logs, assets, artifacts, and payloads). Defaults to
            `data/server` under `consortium_root`.
        release_json_file: The release metadata JSON file under `data`. Its existence
            is validated by `_run_preflight_path_validations`.
        server_config_json_file: The server configuration JSON file under
            `server_data_directory`. Not preflight-validated by this service: it is read
            directly by `start_server.py` before this service is usable, so kept here
            only so plugins and components have a single place to resolve it.
        logging_config_json_file: The logging configuration JSON file under
            `server_data_directory`. Not preflight-validated by this service, for the
            same reason as `server_config_json_file` above.
        user_accounts_json_file: The default seed user accounts JSON file under
            `server_data_directory`. Not preflight-validated by this service because it
            is only read when bootstrapping a newly initialized database.
        role_permissions_json_file: The role permissions JSON file under
            `server_data_directory`. Its existence is validated by
            `_run_preflight_path_validations`.
        server_logs_directory: The directory under `server_data_directory` where server
            log files are written.
        assets_directory: The directory under `server_data_directory` where asset
            resources are stored.
        artifacts_directory: The directory under `server_data_directory` where artifact
            resources are stored.
        payloads_directory: The directory under `server_data_directory` where payload
            resources are stored.
        components_directory: The `consortium/components` directory holding user-created
            components that extend the framework.
        listeners_directory: The listeners subdirectory of the components directory.
        agents_directory: The agents subdirectory of the components directory.
        plugins_directory: The plugins subdirectory of the components directory.
        event_hooks_directory: The event hooks subdirectory of the components directory.

    Raises:
        ConsortiumRolePermissionsFileSystemError: If, when
            `_run_preflight_path_validations` is called, the role permissions file does
            not exist at `role_permissions_json_file`, is a directory, or cannot
            otherwise be confirmed present.
        ConsortiumReleaseFileSystemError: If, when `_run_preflight_path_validations` is
            called, the release file does not exist at `release_json_file`, is a
            directory, or cannot otherwise be confirmed present.
        ConsortiumDirectoryFileSystemError: If, when `_run_preflight_path_validations`
            is called, one of the expected directories cannot be created, or a file
            exists at the path of one of the expected directories instead of a
            directory.
    """

    def __init__(self, server_data_directory: pathlib.Path | None = None) -> None:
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
        # Not preflight-validated here: start_server.py reads the config files before
        # this service exists, through the module-level names above (see the comment at
        # the top of this module for why). Kept as attributes regardless so plugins and
        # components have a single place to resolve them.
        self.server_config_json_file: pathlib.Path = (
            self.server_data_directory / SERVER_CONFIG_FILE_NAME
        )
        self.logging_config_json_file: pathlib.Path = (
            self.server_data_directory / LOGGING_CONFIG_FILE_NAME
        )
        self.user_accounts_json_file: pathlib.Path = (
            self.server_data_directory / "user_accounts.json"
        )
        self.role_permissions_json_file: pathlib.Path = (
            self.server_data_directory / "role_permissions.json"
        )

        # Data directory paths
        self.server_logs_directory: pathlib.Path = self.server_data_directory / "logs"
        self.assets_directory: pathlib.Path = self.server_data_directory / "assets"
        self.artifacts_directory: pathlib.Path = (
            self.server_data_directory / "artifacts"
        )
        self.payloads_directory: pathlib.Path = self.server_data_directory / "payloads"

        # Component directory paths
        self.components_directory: pathlib.Path = (
            self.consortium_root / "consortium" / "components"
        )
        self.listeners_directory: pathlib.Path = self.components_directory / "listeners"
        self.agents_directory: pathlib.Path = self.components_directory / "agents"
        self.plugins_directory: pathlib.Path = self.components_directory / "plugins"
        self.event_hooks_directory: pathlib.Path = (
            self.components_directory / "event_hooks"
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
        # checks required files before reading release metadata or role permissions.
        # `user_accounts.json` is intentionally excluded because it is only needed when
        # bootstrapping a newly initialized database.
        self._validate_required_files_exist()
        self._auto_create_missing_directories()

    def _validate_required_files_exist(self) -> None:
        self._validate_file_exists(
            path=self.role_permissions_json_file,
            error_type=ConsortiumRolePermissionsFileSystemError,
        )
        self._validate_file_exists(
            path=self.release_json_file,
            error_type=ConsortiumReleaseFileSystemError,
        )

    @staticmethod
    def _validate_file_exists(
        path: pathlib.Path,
        error_type: type[
            ConsortiumRolePermissionsFileSystemError | ConsortiumReleaseFileSystemError
        ],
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
            self.components_directory,
            self.listeners_directory,
            self.agents_directory,
            self.plugins_directory,
            self.event_hooks_directory,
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
