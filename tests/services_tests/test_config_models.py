from pathlib import Path

import pytest
from pydantic import ValidationError

from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    GrpcConfigModel,
    ServerConfigModel,
    SSLConfigModel,
)


@pytest.fixture
def server_config_data():
    return {
        "local_host": "127.0.0.1",
        "local_port": 9999,
        "remote_host_whitelist": [],
        "remote_host_blacklist": [],
        "server_header": None,
    }


@pytest.mark.parametrize("field", ["keyfile", "certfile"])
@pytest.mark.parametrize("relative", [True, False])
def test_tls_config_paths_resolve_before_file_validation(
    tmp_path, monkeypatch, field, relative
):
    project_root = Path(__file__).parents[2]
    if relative:
        input_path = str(Path(__file__).relative_to(project_root))
    else:
        tls_file = tmp_path / "server.pem"
        tls_file.touch()
        input_path = tls_file
    working_directory = tmp_path / "other"
    working_directory.mkdir()
    monkeypatch.chdir(path=working_directory)

    config = SSLConfigModel(**{field: input_path})

    expected_path = project_root / input_path
    assert getattr(config, field) == expected_path
    assert config.model_dump(mode="json")[field] == str(expected_path)


@pytest.mark.parametrize("field", ["keyfile", "certfile"])
@pytest.mark.parametrize("directory", [True, False])
def test_tls_config_paths_reject_missing_files_and_directories(
    tmp_path, field, directory
):
    path = tmp_path if directory else tmp_path / "missing.pem"

    with pytest.raises(ValidationError) as exc_info:
        SSLConfigModel(**{field: path})

    error = exc_info.value.errors()[0]
    assert error["loc"] == (field,)
    assert error["type"] == "path_not_file"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([], set()),
        (["plugin", "event-hook"], {"plugin", "event-hook"}),
        ("all", {"plugin", "event-hook", "listener", "agent", "agent-handler"}),
        (
            ["plugin", "all"],
            {"plugin", "event-hook", "listener", "agent", "agent-handler"},
        ),
    ],
)
def test_extension_types_can_be_disabled_by_name_or_all_at_once(
    server_config_data, value, expected
):
    config = ServerConfigModel(**server_config_data, disabled_extension_types=value)
    assert set(config.disabled_extension_types) == expected


@pytest.mark.parametrize(
    "value", [["plugins"], ["all", "plugins"], [13, "all"], "plugin", None]
)
def test_an_unknown_extension_type_cannot_be_disabled(server_config_data, value):
    with pytest.raises(ValidationError) as exc_info:
        ServerConfigModel(**server_config_data, disabled_extension_types=value)
    assert exc_info.value.errors()[0]["loc"][0] == "disabled_extension_types"


def test_log_config_path_allows_new_parents_and_time_template(tmp_path, monkeypatch):
    project_root = Path(__file__).parents[2]
    relative_path = str(
        Path("nonexistent_test_dir") / "new" / "logs" / "{time:YYYY-MM-DDTHH-mm-ss}.log"
    )
    monkeypatch.chdir(path=tmp_path)

    config = LoggingConfigModel(log_file=relative_path)

    expected_path = project_root / relative_path
    assert config.log_file == expected_path
    assert not expected_path.parent.exists()
    assert config.model_dump(mode="json")["log_file"] == str(expected_path)


def test_log_config_path_accepts_existing_file(tmp_path):
    log_file = tmp_path / "server.log"
    log_file.touch()

    config = LoggingConfigModel(log_file=log_file)

    assert config.log_file == log_file


@pytest.mark.parametrize("local_host", ["127.0.0.1", "127.0.0.2", "::1", "localhost"])
def test_grpc_can_listen_on_a_loopback_address(local_host):
    assert GrpcConfigModel(local_host=local_host).local_host == local_host


@pytest.mark.parametrize(
    "local_host", ["0.0.0.0", "::", "10.0.0.5", "build.example.com", ""]
)
def test_grpc_cannot_listen_on_any_other_address(local_host):
    with pytest.raises(ValidationError) as exc_info:
        GrpcConfigModel(local_host=local_host)
    assert exc_info.value.errors()[0]["loc"] == ("local_host",)


def test_grpc_and_rest_need_different_ports():
    with pytest.raises(ValidationError):
        ServerConfigModel(
            local_port=50051, grpc=GrpcConfigModel(enabled=True, local_port=50051)
        )
    ServerConfigModel(local_port=50051, grpc=GrpcConfigModel(local_port=50051))
