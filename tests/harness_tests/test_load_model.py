from pathlib import Path
from unittest.mock import patch

import pytest

from consortium.harness.exceptions import BackendUnavailableError, ModelConfigError
from consortium.harness.load_model import load_model


@pytest.mark.parametrize("provider", ["openai", "anthropic", "ollama"])
def test_loads_each_backend_and_passes_options(tmp_path: Path, provider: str) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        f'llm:\n  provider: " {provider.upper()} "\n  model: " test-model "\n'
        "  options:\n    temperature: 0.2\n",
        encoding="utf-8",
    )
    with patch("consortium.harness.load_model.init_chat_model") as initializer:
        assert load_model(config_path=config) is initializer.return_value
    initializer.assert_called_once_with(
        model="test-model",
        model_provider=provider,
        temperature=0.2,
    )


@pytest.mark.parametrize("provider", ["openai", "anthropic", "ollama"])
def test_missing_backends_explain_installation_options(
    tmp_path: Path, provider: str
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        f"llm:\n  provider: {provider}\n  model: test-model\n",
        encoding="utf-8",
    )
    with (
        patch(
            "consortium.harness.load_model.init_chat_model",
            side_effect=ModuleNotFoundError,
        ),
        pytest.raises(BackendUnavailableError) as raised,
    ):
        load_model(config_path=config)
    assert f"uv sync --all-packages --extra {provider}" in str(raised.value)
    assert f"langchain[{provider}]" in str(raised.value)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("", "Invalid model config"),
        ("[]", "Invalid model config"),
        ("llm: []", "llm"),
        ("llm: {}", "llm.provider"),
        ("llm: {provider: other, model: test}", "llm.provider"),
        ("llm: {provider: [], model: test}", "llm.provider"),
        ("llm: {provider: ollama}", "llm.model"),
        ("llm: {provider: ollama, model: '  '}", "llm.model"),
        ("llm: {provider: ollama, model: 123}", "llm.model"),
        ("llm: {provider: ollama, model: test, options: []}", "llm.options"),
        (
            "llm: {provider: ollama, model: test, options: {1: value}}",
            "llm.options.1",
        ),
        (
            "llm: {provider: ollama, model: test, options: {model: other}}",
            "llm.model",
        ),
        (
            "llm: {provider: ollama, model: test, options: {model_provider: openai}}",
            "llm.provider",
        ),
        (
            "llm: {provider: ollama, model: test, temperature: 0.5}",
            "llm.temperature",
        ),
        ("llm: [", "Invalid YAML"),
        ("!!python/object/apply:builtins.print ['unsafe']", "Invalid YAML"),
    ],
)
def test_invalid_configuration_is_rejected_before_initializing_models(
    tmp_path: Path,
    content: str,
    expected: str,
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(content, encoding="utf-8")
    with (
        patch("consortium.harness.load_model.init_chat_model") as initializer,
        pytest.raises(ModelConfigError) as raised,
    ):
        load_model(config_path=config)
    assert expected in str(raised.value)
    initializer.assert_not_called()


def test_unreadable_file_has_clear_error(tmp_path: Path) -> None:
    missing_config = tmp_path / "missing.yaml"
    with pytest.raises(ModelConfigError, match="Cannot read config file"):
        load_model(config_path=missing_config)


def test_invalid_encoding_has_clear_error(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_bytes(b"\xff")
    with pytest.raises(ModelConfigError, match="Cannot read config file"):
        load_model(config_path=config)


def test_initialization_error_does_not_expose_credentials(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("llm: {provider: openai, model: test}", encoding="utf-8")
    with (
        patch(
            "consortium.harness.load_model.init_chat_model",
            side_effect=ValueError("secret-api-key"),
        ),
        pytest.raises(ModelConfigError) as raised,
    ):
        load_model(config_path=config)
    assert "credentials" in str(raised.value)
    assert "secret-api-key" not in str(raised.value)


@pytest.mark.parametrize(
    ("model", "options"),
    [
        ("123", "{api_key: secret-api-key}"),
        ("test", "{model: override, api_key: secret-api-key}"),
    ],
)
def test_validation_error_does_not_expose_credentials(
    tmp_path: Path,
    model: str,
    options: str,
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        f"llm: {{provider: openai, model: {model}, options: {options}}}",
        encoding="utf-8",
    )
    with pytest.raises(ModelConfigError) as raised:
        load_model(config_path=config)
    assert "llm." in str(raised.value)
    assert "secret-api-key" not in str(raised.value)
