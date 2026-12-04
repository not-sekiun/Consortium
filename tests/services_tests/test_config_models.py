import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel


@pytest.fixture
def server_config_data():
    return {
        "local_host": "127.0.0.1",
        "local_port": 9999,
        "remote_host_whitelist": [],
        "remote_host_blacklist": [],
        "server_header": None,
    }


@pytest.mark.parametrize("field", ["ssl_keyfile", "ssl_certfile"])
@pytest.mark.parametrize("relative", [True, False])
def test_tls_config_paths_resolve_before_file_validation(
    server_config_data, tmp_path, monkeypatch, field, relative
):
    project_root = Path(__file__).parents[2]
    tls_file = tmp_path / "server.pem"
    tls_file.touch()
    input_path = (
        os.path.relpath(path=tls_file, start=project_root) if relative else tls_file
    )
    working_directory = tmp_path / "other"
    working_directory.mkdir()
    monkeypatch.chdir(path=working_directory)

    config = ServerConfigModel(**server_config_data, **{field: input_path})

    expected_path = project_root / input_path
    assert getattr(config, field) == expected_path
    assert config.model_dump(mode="json")[field] == str(expected_path)


@pytest.mark.parametrize("field", ["ssl_keyfile", "ssl_certfile"])
@pytest.mark.parametrize("directory", [True, False])
def test_tls_config_paths_reject_missing_files_and_directories(
    server_config_data, tmp_path, field, directory
):
    path = tmp_path if directory else tmp_path / "missing.pem"

    with pytest.raises(ValidationError) as exc_info:
        ServerConfigModel(**server_config_data, **{field: path})

    error = exc_info.value.errors()[0]
    assert error["loc"] == (field,)
    assert error["type"] == "path_not_file"


def test_log_config_path_allows_new_parents_and_time_template(tmp_path, monkeypatch):
    project_root = Path(__file__).parents[2]
    log_file = tmp_path / "new" / "logs" / "{time:YYYY-MM-DDTHH-mm-ss}.log"
    relative_path = os.path.relpath(path=log_file, start=project_root)
    monkeypatch.chdir(path=tmp_path)

    config = LoggingConfigModel(log_file=relative_path)

    expected_path = project_root / relative_path
    assert config.log_file == expected_path
    assert not log_file.parent.exists()
    assert config.model_dump(mode="json")["log_file"] == str(expected_path)


def test_log_config_path_accepts_existing_file(tmp_path):
    log_file = tmp_path / "server.log"
    log_file.touch()

    config = LoggingConfigModel(log_file=log_file)

    assert config.log_file == log_file
