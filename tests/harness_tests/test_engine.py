from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from consortium.cli.main import run
from consortium.cli.output import EXIT_CANCELLED, EXIT_OK, EXIT_USAGE
from consortium.harness.engine import Engine
from consortium.harness.exceptions import (
    AgentRunError,
    BackendUnavailableError,
    HarnessError,
    ModelConfigError,
)
from consortium.harness.start_harness import HARNESS_CONFIG_YAML_FILE


def test_runs_hello_world_through_real_agent_graph() -> None:
    model = FakeListChatModel(responses=["Hello, world!"])
    with patch("consortium.harness.engine.load_model", return_value=model) as loader:
        engine = Engine(config_path="config.yaml")
    loader.assert_called_once_with(config_path="config.yaml")
    with patch.object(model, "_generate", wraps=model._generate) as generate:
        assert engine.run() == "Hello, world!"
    assert generate.call_args.args[0][0].content == "Say hello world."


def test_accepts_custom_prompt() -> None:
    model = FakeListChatModel(responses=["Hi operator!"])
    with patch("consortium.harness.engine.load_model", return_value=model):
        engine = Engine(config_path="config.yaml")
    with patch.object(model, "_generate", wraps=model._generate) as generate:
        assert engine.run(prompt="Greet operator.") == "Hi operator!"
    assert generate.call_args.args[0][0].content == "Greet operator."


def test_provider_failure_is_reported_without_exposing_credentials() -> None:
    with (
        patch("consortium.harness.engine.load_model"),
        patch("consortium.harness.engine.create_agent") as create,
    ):
        create.return_value.invoke.side_effect = RuntimeError("secret-api-key")
        engine = Engine(config_path="config.yaml")
    with pytest.raises(AgentRunError) as raised:
        engine.run()
    assert "secret-api-key" not in str(raised.value)


def test_cli_harness_without_a_prompt_opens_the_ui_with_the_default_config() -> None:
    with (
        patch("consortium.harness.ui.HarnessUI") as ui_cls,
        patch("consortium.harness.start_harness.Engine") as engine_cls,
    ):
        ui_cls.return_value.run = AsyncMock()
        exit_code = run(argv=["harness"])
    assert exit_code == EXIT_OK
    ui_cls.assert_called_once_with(config_path=HARNESS_CONFIG_YAML_FILE)
    ui_cls.return_value.run.assert_awaited_once_with()
    engine_cls.assert_not_called()


def test_cli_harness_ui_interrupted_exits_cancelled() -> None:
    with patch("consortium.harness.ui.HarnessUI") as ui_cls:
        ui_cls.return_value.run = AsyncMock(side_effect=KeyboardInterrupt)
        exit_code = run(argv=["harness"])
    assert exit_code == EXIT_CANCELLED


def test_cli_harness_prompt_runs_once_with_the_default_config(capsys) -> None:
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        engine_cls.return_value.run.return_value = "Hello, world!"
        exit_code = run(argv=["harness", "-p", "Say hello world."])
    assert exit_code == EXIT_OK
    engine_cls.assert_called_once_with(config_path=HARNESS_CONFIG_YAML_FILE)
    engine_cls.return_value.run.assert_called_once_with(prompt="Say hello world.")
    assert capsys.readouterr().out == "Hello, world!\n"


def test_cli_harness_runs_with_custom_config_and_prompt(
    tmp_path: Path,
    capsys,
) -> None:
    config = tmp_path / "custom.yaml"
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        engine_cls.return_value.run.return_value = "Pong"
        exit_code = run(argv=["harness", "-c", str(config), "-p", "Ping"])
    assert exit_code == EXIT_OK
    engine_cls.assert_called_once_with(config_path=config)
    engine_cls.return_value.run.assert_called_once_with(prompt="Ping")
    assert capsys.readouterr().out == "Pong\n"


@pytest.mark.parametrize(
    "error",
    [
        HarnessError("application error"),
        ModelConfigError("bad config"),
        BackendUnavailableError("missing extra"),
        AgentRunError("backend offline"),
    ],
)
def test_cli_harness_reports_errors_without_traceback(
    error: HarnessError,
    capsys,
) -> None:
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        if isinstance(error, AgentRunError):
            engine_cls.return_value.run.side_effect = error
        else:
            engine_cls.side_effect = error
        exit_code = run(argv=["harness", "-c", "config.yaml", "-p", "Hi"])
    assert exit_code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert str(error) in stderr
    assert "Traceback" not in stderr
