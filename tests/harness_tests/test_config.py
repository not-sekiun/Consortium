from pathlib import Path

import pytest

from consortium.harness.config import load_config
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.policy import Mode, Risk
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


def test_the_permissions_block_is_optional(tmp_path):
    permissions = load_config(_write(tmp_path, _LLM)).permissions
    assert (permissions.mode, permissions.rules) == (Mode.ASK_RISKY, [])


def test_the_permissions_block_is_read(tmp_path):
    permissions = load_config(
        _write(
            tmp_path,
            _LLM + "permissions:\n  mode: ask_all\n  rules:\n"
            "    - tool: read_file\n"
            "      when: {path: {glob: ['**/*.pem']}, size: {eq: 3}}\n"
            "      risk: forbidden\n"
            "    - tool: 'mcp_*'\n      risk: safe\n",
        )
    ).permissions
    assert permissions.mode is Mode.ASK_ALL
    first, second = permissions.rules
    assert (first.tool, first.risk) == ("read_file", Risk.FORBIDDEN)
    assert first.when["path"].glob == ["**/*.pem"]
    assert first.when["size"].eq == 3
    assert (second.tool, second.when, second.risk) == ("mcp_*", {}, Risk.SAFE)


@pytest.mark.parametrize(
    "permissions",
    [
        "  mode: yolo\n",
        "  bypass: true\n",
        "  rules:\n    - tool: run_shell\n      risk: harmless\n",
        "  rules:\n    - tool: ''\n      risk: safe\n",
        "  rules:\n    - risk: safe\n",
        "  rules:\n    - tool: run_shell\n      risk: safe\n      extra: 1\n",
        "  rules:\n    - tool: run_shell\n      when: {command: {}}\n      risk: safe\n",
        "  rules:\n    - tool: run_shell\n"
        "      when: {command: {eq: ls, prefix: ls}}\n      risk: safe\n",
        "  rules:\n    - tool: run_shell\n"
        "      when: {command: {regex: '('}}\n      risk: safe\n",
        "  rules:\n    - tool: run_shell\n"
        "      when: {command: {in: []}}\n      risk: safe\n",
        "  rules:\n    - tool: run_shell\n"
        "      when: {command: {glob: []}}\n      risk: safe\n",
        "  rules:\n    - tool: run_shell\n"
        "      when: {command: {starts: ls}}\n      risk: safe\n",
        "  rules:\n    - tool: run_shell\n"
        "      when: {command: {in_: [ls]}}\n      risk: safe\n",
        "  rules:\n    - tool: read_file\n      when: {path: {glob: ''}}\n      risk: safe\n",
        "  rules:\n    - tool: read_file\n"
        "      when: {path: {glob: ['*.md', '']}}\n      risk: safe\n",
        *(
            f"  rules:\n    - tool: read_file\n      when: {{path: {{{test}: null}}}}\n"
            "      risk: safe\n"
            for test in ("in", "prefix", "regex", "glob")
        ),
    ],
)
def test_invalid_permissions_blocks_are_rejected(tmp_path, permissions):
    with pytest.raises(ModelConfigError) as raised:
        load_config(_write(tmp_path, _LLM + "permissions:\n" + permissions))
    assert "permissions" in str(raised.value)


@pytest.mark.parametrize(
    "text",
    [
        "permissions:\n  dangerously_skip_permissions: true\n",
        "dangerously_skip_permissions: true\n",
    ],
)
def test_the_bypass_flag_cannot_be_set_in_the_config(tmp_path, text):
    with pytest.raises(ModelConfigError):
        load_config(_write(tmp_path, _LLM + text))


def test_a_misspelt_section_is_rejected(tmp_path):
    with pytest.raises(ModelConfigError) as raised:
        load_config(_write(tmp_path, _LLM + "permission:\n  mode: ask_all\n"))
    assert "permission" in str(raised.value)


def test_eq_may_match_null(tmp_path):
    config = load_config(
        _write(
            tmp_path,
            _LLM + "permissions:\n  rules:\n    - tool: read_file\n"
            "      when: {path: {eq: null}}\n      risk: forbidden\n",
        )
    )
    assert config.permissions.rules[0].when["path"].eq is None


def test_the_history_block_is_optional(tmp_path):
    history = load_config(_write(tmp_path, _LLM)).history
    assert (history.summarize_at_tokens, history.keep_tokens) == (24_000, 6_000)


def test_the_history_limit_can_be_set_or_turned_off(tmp_path):
    history = load_config(
        _write(
            tmp_path,
            _LLM + "history:\n  summarize_at_tokens: 8000\n  keep_tokens: 2000\n",
        )
    ).history
    assert (history.summarize_at_tokens, history.keep_tokens) == (8_000, 2_000)
    off = load_config(
        _write(tmp_path, _LLM + "history:\n  summarize_at_tokens: null\n")
    )
    assert off.history.summarize_at_tokens is None


@pytest.mark.parametrize(
    "history",
    [
        "  summarize_at_tokens: 500\n",
        "  summarize_at_tokens: 8000\n  keep_tokens: 8000\n",
        "  keep_tokens: 0\n",
        "  summarize_at_tokens: '8000'\n",
        "  max_tokens: 8000\n",
    ],
)
def test_invalid_history_blocks_are_rejected(tmp_path, history):
    with pytest.raises(ModelConfigError) as raised:
        load_config(_write(tmp_path, _LLM + "history:\n" + history))
    assert "history" in str(raised.value)
