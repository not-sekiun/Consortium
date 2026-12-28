import pathlib
from typing import Protocol


class PathsServiceProtocol(Protocol):
    """The files and directories the server uses.

    Attributes:
        consortium_root: The project root directory.
        server_data_directory: The directory holding the server's data: its
            configuration, logs, assets, artifacts and payloads.
        release_json_file: The release metadata JSON file.
        server_config_yaml_file: The server configuration YAML file that is in use.
        server_logs_directory: The directory where server log files are written.
        assets_directory: The directory where asset resources are stored.
        artifacts_directory: The directory where artifact resources are stored.
        payloads_directory: The directory where payload resources are stored.
        extensions_directory: The directory holding the extensions of the server.
    """

    consortium_root: pathlib.Path
    server_data_directory: pathlib.Path
    release_json_file: pathlib.Path
    server_config_yaml_file: pathlib.Path
    server_logs_directory: pathlib.Path
    assets_directory: pathlib.Path
    artifacts_directory: pathlib.Path
    payloads_directory: pathlib.Path
    extensions_directory: pathlib.Path
