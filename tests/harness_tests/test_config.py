from pathlib import Path

import pytest

from consortium.harness.config import CONSORTIUM_ROOT, load_config
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.policy import Mode, Risk
from consortium.harness.start_harness import HARNESS_CONFIG_YAML_FILE

_LLM = "llm:\n  provider: ollama\n  model: llama3.2\n"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "harness.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_servers_section_is_optional(tmp_path):
    assert load_config(_write(tmp_path, _LLM)).servers == {}


def test_the_shipped_config_names_a_server():
    (server,) = load_config(HARNESS_CONFIG_YAML_FILE).servers.values()
    assert (server.remote_host, server.remote_port) == ("127.0.0.1", 9999)


def _servers(server: str, name: str = "lab") -> str:
    return f"{_LLM}servers:\n  {name}: {{{server}}}\n"


@pytest.mark.parametrize(
    "server",
    [
        "remote_host: h, remote_port: 0, username: u, password: hunter2",
        "remote_host: h, remote_port: '9999', username: u, password: hunter2",
        "remote_host: h, remote_port: 9999, password: hunter2",
        "remote_host: h, remote_port: 9999, username: '  ', password: hunter2",
        "remote_host: h, remote_port: 9999, username: u, password: hunter2, extra: 1",
    ],
)
def test_invalid_servers_are_rejected_without_echoing_the_password(tmp_path, server):
    with pytest.raises(ModelConfigError) as raised:
        load_config(_write(tmp_path, _servers(server)))
    assert "lab" in str(raised.value)
    assert "hunter2" not in str(raised.value)


# A name must be one word to be typed in a command, and must not look like an address.
@pytest.mark.parametrize("name", ["'two words'", "'admin@host'", "''", "-lab"])
def test_a_server_name_that_cannot_be_typed_is_rejected(tmp_path, name):
    server = "remote_host: h, remote_port: 9999, username: u, password: hunter2"
    with pytest.raises(ModelConfigError):
        load_config(_write(tmp_path, _servers(server, name=name)))


def test_server_fields_are_trimmed_but_the_password_is_kept_as_written(tmp_path):
    text = _servers(
        "remote_host: ' h ', remote_port: 9999, username: ' u ', password: ' pass word '"
    )
    server = load_config(_write(tmp_path, text)).servers["lab"]
    assert (server.remote_host, server.username) == ("h", "u")
    assert server.password.get_secret_value() == " pass word "


def test_relative_paths_are_found_from_the_project_root(tmp_path):
    text = _servers(
        "remote_host: h, remote_port: 9999, username: u, password: p, "
        "use_tls: true, tls_ca_file: ca.pem"
    )
    text += (
        "workspace: {root: ws}\n"
        "permissions: {audit_log: audit}\n"
        "logging: {log_file: harness.log}\n"
    )
    config = load_config(_write(tmp_path, text))
    server = config.servers["lab"]
    assert (server.use_tls, server.tls_ca_file) == (
        True,
        str(CONSORTIUM_ROOT / "ca.pem"),
    )
    assert config.workspace is not None
    assert config.workspace.root == str(CONSORTIUM_ROOT / "ws")
    assert config.permissions.audit_log == str(CONSORTIUM_ROOT / "audit")
    assert config.logging.log_file == str(CONSORTIUM_ROOT / "harness.log")


def test_overrides_replace_only_the_settings_they_name(tmp_path):
    text = (
        _LLM + "  options: {temperature: 0.5}\n"
        "permissions:\n  mode: ask_all\n"
        "  rules: [{tool: read_file, risk: risky}]\n"
        "workspace: null\n"
    )
    config = load_config(
        _write(tmp_path, text),
        overrides={
            "llm.model": "qwen3",
            "permissions.max_tool_calls_per_turn": 7,
            "workspace.root": str(tmp_path / "ws"),
            "history.summarize_at_tokens": None,
            "logging.level": "DEBUG",
        },
    )
    assert (config.llm.provider, config.llm.model) == ("ollama", "qwen3")
    assert config.llm.options == {"temperature": 0.5}
    assert config.permissions.mode is Mode.ASK_ALL
    assert config.permissions.rules[0].risk is Risk.RISKY
    assert config.permissions.max_tool_calls_per_turn == 7
    assert config.workspace is not None
    assert config.workspace.root == str(tmp_path / "ws")
    assert config.history.summarize_at_tokens is None
    assert config.logging.level == "DEBUG"


@pytest.mark.parametrize(
    "overrides",
    [
        {"history.keep_tokens": 1_000_000},
        # The file has no workspace section, so its folder is missing.
        {"workspace.command_timeout_seconds": 5},
    ],
)
def test_an_invalid_override_is_reported_as_one(tmp_path, overrides):
    with pytest.raises(ModelConfigError, match="Invalid harness option"):
        load_config(_write(tmp_path, _LLM), overrides=overrides)


def test_an_override_does_not_hide_an_invalid_file(tmp_path):
    path = _write(tmp_path, "llm: {provider: ollama, model: 1}\n")
    with pytest.raises(ModelConfigError, match="Invalid model config"):
        load_config(path, overrides={"llm.model": "qwen3"})


@pytest.mark.parametrize(
    "logging", ["{level: loud}", "{colorize: true}", "{log_file: ''}"]
)
def test_invalid_logging_is_refused(tmp_path, logging):
    with pytest.raises(ModelConfigError, match="logging"):
        load_config(_write(tmp_path, f"{_LLM}logging: {logging}\n"))


@pytest.mark.parametrize("terminal", ["{color: true}", "{symbols: emoji}", "{font: x}"])
def test_invalid_terminal_settings_are_refused(tmp_path, terminal):
    with pytest.raises(ModelConfigError, match="terminal"):
        load_config(_write(tmp_path, f"{_LLM}terminal: {terminal}\n"))


def test_an_impossible_date_is_invalid_yaml(tmp_path):
    with pytest.raises(ModelConfigError, match="Invalid YAML"):
        load_config(_write(tmp_path, "llm: {model: 2026-13-01}\n"))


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


def test_opsec_and_mitre_permission_rules_load_from_yaml(tmp_path):
    config = load_config(
        _write(
            tmp_path,
            _LLM
            + "permissions:\n"
            + "  rules:\n"
            + "    - tool: task_agent\n"
            + "      opsec:\n"
            + "        min_level: high\n"
            + "      risk: forbidden\n"
            + "    - tool: task_agent\n"
            + "      mitre:\n"
            + "        techniques: [t1003, t1059.001]\n"
            + "        tactics: [Credential-Access]\n"
            + "      risk: forbidden\n",
        )
    )
    assert len(config.permissions.rules) == 2
    assert config.permissions.rules[0].opsec is not None
    assert config.permissions.rules[0].opsec.min_level.value == "HIGH"
    assert config.permissions.rules[1].mitre is not None
    assert config.permissions.rules[1].mitre.techniques == ["T1003", "T1059.001"]
    assert config.permissions.rules[1].mitre.tactics == ["credential-access"]


@pytest.mark.parametrize(
    "rule_yaml",
    [
        "    - tool: task_agent\n      opsec:\n      risk: safe\n",
        "    - tool: task_agent\n      opsec: null\n      risk: safe\n",
        "    - tool: task_agent\n      opsec: {}\n      risk: safe\n",
        "    - tool: task_agent\n      mitre:\n      risk: safe\n",
        "    - tool: task_agent\n      mitre: null\n      risk: safe\n",
        "    - tool: task_agent\n      mitre: {}\n      risk: safe\n",
    ],
)
def test_explicit_null_or_empty_opsec_mitre_filters_are_rejected(tmp_path, rule_yaml):
    with pytest.raises(ModelConfigError):
        load_config(_write(tmp_path, _LLM + "permissions:\n  rules:\n" + rule_yaml))
