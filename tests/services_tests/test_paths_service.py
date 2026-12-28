import pathlib

from loguru import logger

from consortium.server.services import paths_service
from consortium.server.services.paths_service import (
    SERVER_CONFIG_FILE_NAME,
    PathsService,
    default_server_data_directory,
    resolve_consortium_root,
)


def test_consortium_root_is_the_repository_root():
    root = resolve_consortium_root()

    assert (root / "consortium" / "server" / "services" / "paths_service.py").is_file()


def test_default_server_data_directory_is_relative_to_the_module(monkeypatch, tmp_path):
    monkeypatch.setattr(
        paths_service,
        "__file__",
        str(tmp_path / "consortium" / "server" / "services" / "paths_service.py"),
    )

    assert default_server_data_directory() == tmp_path.resolve() / "data" / "server"


def test_module_helpers_do_not_log():
    # start_server.py relies on this: it reads these before logging is configured.
    messages = []
    sink_id = logger.add(messages.append, level="TRACE")
    try:
        default_server_data_directory()
        resolve_consortium_root()
    finally:
        logger.remove(sink_id)

    assert messages == []


def test_service_config_paths_match_the_module_values():
    service = PathsService()

    assert service.server_data_directory == default_server_data_directory()
    assert service.server_config_yaml_file == (
        default_server_data_directory() / SERVER_CONFIG_FILE_NAME
    )


def test_server_data_directory_override(tmp_path: pathlib.Path):
    service = PathsService(server_data_directory=tmp_path)

    assert service.server_data_directory == tmp_path
    assert service.server_config_yaml_file == tmp_path / SERVER_CONFIG_FILE_NAME


def test_server_config_file_override(monkeypatch, tmp_path: pathlib.Path):
    monkeypatch.chdir(tmp_path)

    service = PathsService(server_config_yaml_file=pathlib.Path("other.yaml"))

    assert service.server_config_yaml_file == tmp_path / "other.yaml"
    assert service.server_data_directory == default_server_data_directory()
