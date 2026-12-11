from pathlib import Path

import pytest

from consortium.harness.config import load_config
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.start_harness import HARNESS_CONFIG_YAML_FILE

_LLM = "llm:\n  provider: ollama\n  model: llama3.2\n"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "harness.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_server_section_is_optional(tmp_path):
    assert load_config(_write(tmp_path, _LLM)).server is None


def test_the_shipped_config_names_a_server():
    server = load_config(HARNESS_CONFIG_YAML_FILE).server
    assert server is not None
    assert (server.remote_host, server.remote_port) == ("127.0.0.1", 9999)


@pytest.mark.parametrize(
    "server",
    [
        "  remote_host: h\n  remote_port: 0\n  username: u\n  password: hunter2\n",
        "  remote_host: h\n  remote_port: '9999'\n  username: u\n  password: hunter2\n",
        "  remote_host: h\n  remote_port: 9999\n  password: hunter2\n",
        "  remote_host: h\n  remote_port: 9999\n  username: u\n  password: hunter2\n"
        "  extra: 1\n",
    ],
)
def test_invalid_server_sections_are_rejected_without_echoing_the_password(
    tmp_path, server
):
    with pytest.raises(ModelConfigError) as raised:
        load_config(_write(tmp_path, _LLM + "server:\n" + server))
    assert "server" in str(raised.value)
    assert "hunter2" not in str(raised.value)


def test_server_fields_are_trimmed_but_the_password_is_kept_as_written(tmp_path):
    server = load_config(
        _write(
            tmp_path,
            _LLM + "server:\n  remote_host: ' h '\n  remote_port: 9999\n"
            "  username: ' u '\n  password: ' pass word '\n",
        )
    ).server
    assert server is not None
    assert (server.remote_host, server.username) == ("h", "u")
    assert server.password.get_secret_value() == " pass word "


def test_a_blank_username_is_rejected(tmp_path):
    with pytest.raises(ModelConfigError):
        load_config(
            _write(
                tmp_path,
                _LLM + "server:\n  remote_host: h\n  remote_port: 9999\n"
                "  username: '  '\n  password: p\n",
            )
        )
