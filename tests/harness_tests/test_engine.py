import asyncio
from pathlib import Path
from unittest.mock import ANY, AsyncMock, patch

import pytest

from consortium.cli.commands.harness import PERMISSION_MODES
from consortium.cli.main import run
from consortium.cli.output import EXIT_CANCELLED, EXIT_OK, EXIT_USAGE
from consortium.harness.engine import Engine
from consortium.harness.exceptions import (
    AgentRunError,
    BackendUnavailableError,
    HarnessError,
    ModelConfigError,
)
from consortium.harness.permissions.policy import Mode, Permissions
from consortium.harness.permissions.review import Reject, ReviewItem
from consortium.harness.start_harness import HARNESS_CONFIG_YAML_FILE
from tests.harness_tests.fakes import ScriptedModel, harness_config, tool_call


def _engine_with(model: ScriptedModel) -> Engine:
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        return Engine(config_path="config.yaml")


def test_runs_hello_world_through_real_agent_graph() -> None:
    model = ScriptedModel.replying("Hello, world!")
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model", return_value=model) as loader,
    ):
        engine = Engine(config_path="config.yaml")
    loader.assert_called_once_with(config_path="config.yaml")
    assert engine.run() == "Hello, world!"
    assert model.prompts[-1][-1].content == "Say hello world."


def test_accepts_custom_prompt() -> None:
    model = ScriptedModel.replying("Hi operator!")
    engine = _engine_with(model)
    assert engine.run(prompt="Greet operator.") == "Hi operator!"
    assert model.prompts[-1][-1].content == "Greet operator."


def test_each_prompt_is_sent_after_the_conversation_so_far() -> None:
    model = ScriptedModel.replying("Hello, Ada.", "Your name is Ada.")
    engine = _engine_with(model)
    engine.run(prompt="My name is Ada.")
    assert engine.run(prompt="What is my name?") == "Your name is Ada."
    sent = [(message.type, message.content) for message in model.prompts[-1]]
    assert sent == [
        ("human", "My name is Ada."),
        ("ai", "Hello, Ada."),
        ("human", "What is my name?"),
    ]
    assert len(engine.history) == 4


def test_reset_starts_a_new_conversation() -> None:
    model = ScriptedModel.replying("Hello, Ada.", "I do not know.")
    engine = _engine_with(model)
    engine.run(prompt="My name is Ada.")
    engine.reset()
    assert engine.history == []
    engine.run(prompt="What is my name?")
    assert [message.content for message in model.prompts[-1]] == ["What is my name?"]


def test_a_failed_turn_is_not_remembered() -> None:
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model"),
        patch("consortium.harness.engine.create_agent") as create,
    ):
        create.return_value.ainvoke = AsyncMock(side_effect=RuntimeError("down"))
        engine = Engine(config_path="config.yaml")
    with pytest.raises(AgentRunError):
        engine.run(prompt="Hello?")
    assert engine.history == []


def test_a_turn_cancelled_during_review_is_not_remembered() -> None:
    model = ScriptedModel.replying(
        "Hello, Ada.",
        tool_call("run_shell", {"command": "touch notes.txt"}),
        "Hi again.",
    )
    engine = _engine_with(model)
    engine.run(prompt="My name is Ada.")
    kept = engine.history

    async def cancel(item: ReviewItem) -> Reject:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(engine.arun("Make a file.", reviewer=cancel))
    assert engine.history == kept
    # The paused turn's checkpoints are gone with it.
    assert not list(engine._checkpointer.list(None))


def test_provider_failure_is_reported_without_exposing_credentials() -> None:
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model"),
        patch("consortium.harness.engine.create_agent") as create,
    ):
        create.return_value.ainvoke = AsyncMock(
            side_effect=RuntimeError("secret-api-key")
        )
        engine = Engine(config_path="config.yaml")
    with pytest.raises(AgentRunError) as raised:
        engine.run()
    assert "secret-api-key" not in str(raised.value)


def test_cli_harness_without_a_prompt_opens_the_ui_with_the_default_config() -> None:
    with (
        patch("consortium.harness.ui.HarnessUI") as ui_cls,
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch("consortium.harness.start_harness._has_terminal", return_value=True),
    ):
        ui_cls.return_value.run = AsyncMock()
        exit_code = run(argv=["harness"])
    assert exit_code == EXIT_OK
    ui_cls.assert_called_once_with(
        config_path=HARNESS_CONFIG_YAML_FILE, permissions=ANY
    )
    permissions = ui_cls.call_args.kwargs["permissions"]
    assert (permissions.mode, permissions.bypass) == (Mode.ASK_RISKY, False)
    ui_cls.return_value.run.assert_awaited_once_with()
    engine_cls.assert_not_called()


def test_cli_harness_ui_interrupted_exits_cancelled() -> None:
    with (
        patch("consortium.harness.ui.HarnessUI") as ui_cls,
        patch("consortium.harness.start_harness._has_terminal", return_value=True),
    ):
        ui_cls.return_value.run = AsyncMock(side_effect=KeyboardInterrupt)
        exit_code = run(argv=["harness"])
    assert exit_code == EXIT_CANCELLED


def test_cli_harness_prompt_runs_once_with_the_default_config(capsys) -> None:
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        engine_cls.return_value.run.return_value = "Hello, world!"
        exit_code = run(argv=["harness", "-p", "Say hello world."])
    assert exit_code == EXIT_OK
    engine_cls.assert_called_once_with(
        config_path=HARNESS_CONFIG_YAML_FILE, permissions=ANY
    )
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
    engine_cls.assert_called_once_with(config_path=config, permissions=ANY)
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


def test_cli_harness_passes_the_permission_flags() -> None:
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        engine_cls.return_value.run.return_value = "Done"
        exit_code = run(
            argv=[
                "harness",
                "--permission-mode",
                "ask_all",
                "--dangerously-skip-permissions",
                "-p",
                "Go",
            ]
        )
    assert exit_code == EXIT_OK
    permissions: Permissions = engine_cls.call_args.kwargs["permissions"]
    assert (permissions.mode, permissions.bypass) == (Mode.ASK_ALL, True)


def test_cli_harness_refuses_an_unknown_permission_mode(capsys) -> None:
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        pytest.raises(SystemExit) as exited,
    ):
        run(argv=["harness", "--permission-mode", "yolo", "-p", "Go"])
    assert exited.value.code == 2
    assert "invalid choice: 'yolo'" in capsys.readouterr().err
    engine_cls.assert_not_called()


def test_the_cli_offers_every_permission_mode() -> None:
    assert PERMISSION_MODES == tuple(mode.value for mode in Mode)


def _permissions_for(argv: list[str]) -> Permissions:
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        engine_cls.return_value.run.return_value = "Done"
        assert run(argv=["harness", *argv, "-p", "Go"]) == EXIT_OK
    return engine_cls.call_args.kwargs["permissions"]


def test_the_permission_mode_comes_from_the_config(tmp_path: Path) -> None:
    config = tmp_path / "harness.yaml"
    config.write_text(
        "llm: {provider: ollama, model: m}\npermissions: {mode: ask_all}\n",
        encoding="utf-8",
    )
    assert _permissions_for(["-c", str(config)]).mode is Mode.ASK_ALL
    flagged = _permissions_for(["-c", str(config), "--permission-mode", "allow_all"])
    assert flagged.mode is Mode.ALLOW_ALL


def test_an_engine_without_permissions_takes_the_mode_from_the_config() -> None:
    with (
        patch(
            "consortium.harness.engine.load_config",
            return_value=harness_config(mode="ask_all"),
        ),
        patch(
            "consortium.harness.engine.load_model",
            return_value=ScriptedModel.replying("Hi"),
        ),
    ):
        engine = Engine(config_path="config.yaml")
    assert engine.permissions.mode is Mode.ASK_ALL
    assert engine.permissions.bypass is False


def test_an_unreadable_config_leaves_the_default_mode(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"
    assert _permissions_for(["-c", str(missing)]).mode is Mode.ASK_RISKY
