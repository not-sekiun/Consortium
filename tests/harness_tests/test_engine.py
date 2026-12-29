import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, get_args
from unittest.mock import ANY, AsyncMock, patch

import pytest
from langchain.messages import AIMessage, ToolMessage
from langchain.tools import BaseTool, tool
from langchain_core.outputs import ChatResult
from loguru import logger

from consortium.cli.commands.harness import PERMISSION_MODES, PROVIDERS
from consortium.cli.main import run
from consortium.cli.output import EXIT_CANCELLED, EXIT_OK, EXIT_USAGE
from consortium.harness.config import LLMConfig
from consortium.harness.engine import Engine
from consortium.harness.exceptions import (
    AgentRunError,
    BackendUnavailableError,
    HarnessError,
    ModelConfigError,
)
from consortium.harness.permissions.policy import (
    Classification,
    Mode,
    Permissions,
    Risk,
)
from consortium.harness.permissions.review import (
    Approve,
    Reject,
    ReviewItem,
    reject_all,
)
from consortium.harness.permissions.tagging import risk
from consortium.harness.start_harness import HARNESS_CONFIG_YAML_FILE
from consortium.harness.system_prompt import DEFAULT_SYSTEM_PROMPT
from tests.harness_tests.fakes import (
    ScriptedModel,
    act,
    harness_config,
    tool_call,
    tool_calls,
)


def _engine_with(model: ScriptedModel, tools: list[BaseTool] | None = None) -> Engine:
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        return Engine(config_path="config.yaml", tools=tools)


def test_runs_hello_world_through_real_agent_graph() -> None:
    model = ScriptedModel.replying("Hello, world!")
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model", return_value=model) as loader,
    ):
        engine = Engine(config_path="config.yaml")
    loader.assert_called_once_with(config_path="config.yaml", overrides=None)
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


def test_a_turn_that_fails_before_any_tool_call_is_not_remembered() -> None:
    # The script has no answer, so the model fails.
    engine = _engine_with(ScriptedModel.replying())
    with pytest.raises(AgentRunError):
        engine.run(prompt="Hello?")
    assert engine.history == []


def _summary(engine: Engine) -> list[tuple[str, str]]:
    return [(message.type, message.text) for message in engine.history]


def test_a_turn_that_fails_later_keeps_the_calls_it_made() -> None:
    model = ScriptedModel.replying(tool_call("act", {"command": "safe make"}))
    engine = _engine_with(model, tools=[act])
    for _ in range(2):
        with pytest.raises(AgentRunError):
            engine.run(prompt="Build it.")
    # The second turn fails before it makes a call.
    kept = [("human", "Build it."), ("ai", ""), ("tool", "Did: safe make")]
    assert _summary(engine) == kept

    model.messages = iter([AIMessage("Built.")])
    engine.run(prompt="Carry on.")
    assert [(m.type, m.text) for m in model.prompts[-1]] == [
        *kept,
        ("human", "Carry on."),
    ]


def test_a_call_cancelled_while_it_runs_is_kept_with_a_result() -> None:
    started = asyncio.Event()

    @risk(lambda args: Classification(Risk.SAFE, "It only waits."))
    @tool
    async def wait() -> str:
        """Wait for ever."""
        started.set()
        await asyncio.Event().wait()
        return ""

    model = ScriptedModel.replying(
        tool_call("act", {"command": "safe make"}), tool_calls(("wait", {}))
    )
    engine = _engine_with(model, tools=[act, wait])

    async def cancel_it() -> None:
        turn = asyncio.create_task(engine.arun("Go.", reviewer=reject_all))
        await started.wait()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    asyncio.run(cancel_it())
    *_, first, asked, second = engine.history
    assert first.text == "Did: safe make"
    # Providers refuse a call without a result.
    assert isinstance(asked, AIMessage) and isinstance(second, ToolMessage)
    assert second.tool_call_id == asked.tool_calls[0]["id"]
    assert second.status == "error"


def test_a_call_cancelled_during_its_review_is_not_kept() -> None:
    model = ScriptedModel.replying(
        tool_call("act", {"command": "safe make"}),
        tool_call("act", {"command": "risky make install"}),
    )
    engine = _engine_with(model, tools=[act])

    async def cancel(item: ReviewItem) -> Reject:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(engine.arun("Install it.", reviewer=cancel))
    assert _summary(engine) == [
        ("human", "Install it."),
        ("ai", ""),
        ("tool", "Did: safe make"),
    ]


def test_a_turn_cancelled_during_its_first_review_is_not_remembered() -> None:
    model = ScriptedModel.replying(
        "Hello, Ada.",
        tool_call("act", {"command": "risky touch notes.txt"}),
        "Hi again.",
    )
    engine = _engine_with(model, tools=[act])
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
    class RateLimitError(Exception):
        status_code = 429

    class RefusingModel(ScriptedModel):
        def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
            raise RateLimitError("secret-api-key")

    logged: list[str] = []
    sink = logger.add(logged.append)
    engine = _engine_with(RefusingModel.replying())
    try:
        with pytest.raises(AgentRunError) as raised:
            engine.run()
    finally:
        logger.remove(sink)
    # The kind of failure is in the message and the log, its text in neither.
    for text in (str(raised.value), "".join(logged)):
        assert "RateLimitError (HTTP 429)" in text
        assert "secret-api-key" not in text


# Opening the UI sets NO_COLOR for the whole process.
@pytest.fixture(autouse=True)
def restore_no_color(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "")


def test_cli_harness_without_a_prompt_opens_the_ui_with_the_default_config() -> None:
    with (
        patch("consortium.harness.ui.harness_ui.HarnessUI") as ui_cls,
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch("consortium.harness.start_harness._has_terminal", return_value=True),
    ):
        ui_cls.return_value.run = AsyncMock()
        exit_code = run(argv=["harness"])
    assert exit_code == EXIT_OK
    ui_cls.assert_called_once_with(
        config_path=HARNESS_CONFIG_YAML_FILE,
        terminal=ANY,
        engine_factory=ANY,
        permissions=ANY,
        overrides={},
        server=None,
    )
    permissions = ui_cls.call_args.kwargs["permissions"]
    assert (permissions.mode, permissions.bypass) == (Mode.ASK_RISKY, False)
    ui_cls.return_value.run.assert_awaited_once_with()
    engine_cls.assert_not_called()


def test_cli_harness_ui_interrupted_exits_cancelled() -> None:
    with (
        patch("consortium.harness.ui.harness_ui.HarnessUI") as ui_cls,
        patch("consortium.harness.start_harness._has_terminal", return_value=True),
    ):
        ui_cls.return_value.run = AsyncMock(side_effect=KeyboardInterrupt)
        exit_code = run(argv=["harness"])
    assert exit_code == EXIT_CANCELLED


def test_cli_harness_prompt_runs_once_with_the_default_config(capsys) -> None:
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch(
            "consortium.harness.start_harness.load_config",
            return_value=harness_config(),
        ),
    ):
        engine_cls.return_value.arun = AsyncMock(return_value="Hello, world!")
        engine_cls.return_value.close = AsyncMock()
        exit_code = run(argv=["harness", "-p", "Say hello world."])
    assert exit_code == EXIT_OK
    engine_cls.assert_called_once_with(
        config_path=HARNESS_CONFIG_YAML_FILE,
        permissions=ANY,
        servers=ANY,
        overrides={},
    )
    engine_cls.return_value.arun.assert_awaited_once_with(
        prompt="Say hello world.", reviewer=ANY
    )
    engine_cls.return_value.close.assert_awaited_once()
    assert capsys.readouterr().out == "Hello, world!\n"


_TWO_SERVERS = """
llm: {provider: ollama, model: fake}
servers:
  lab: {remote_host: 127.0.0.1, remote_port: 1, username: admin, password: admin}
  prod: {remote_host: 127.0.0.1, remote_port: 2, username: admin, password: admin}
logging: {log_file: null}
"""


@pytest.mark.parametrize(
    ("options", "opened"), [([], ["lab"]), (["--server", "prod"], ["prod"])]
)
def test_cli_harness_opens_the_first_server_or_the_one_named(
    tmp_path: Path, options: list[str], opened: list[str]
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(_TWO_SERVERS, encoding="utf-8")
    seen = []

    async def arun(**_: Any) -> str:
        seen.extend(engine_cls.call_args.kwargs["servers"].open_names)
        return "Pong"

    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        engine_cls.return_value.arun = arun
        engine_cls.return_value.close = AsyncMock()
        exit_code = run(argv=["harness", "-c", str(config), "-p", "Ping", *options])
    assert exit_code == EXIT_OK
    assert seen == opened


@pytest.mark.parametrize("options", [[], ["-p", "Ping"]])
def test_cli_harness_reports_an_unknown_server(
    tmp_path: Path, capsys, options: list[str]
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(_TWO_SERVERS, encoding="utf-8")
    with patch("consortium.harness.start_harness.Engine") as engine_cls:
        exit_code = run(
            argv=["harness", "-c", str(config), "--server", "other", *options]
        )
    assert exit_code == EXIT_USAGE
    engine_cls.assert_not_called()
    stderr = capsys.readouterr().err
    assert all(name in stderr for name in ("other", "lab", "prod"))


def test_cli_harness_runs_with_custom_config_and_prompt(
    tmp_path: Path,
    capsys,
) -> None:
    config = tmp_path / "custom.yaml"
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch(
            "consortium.harness.start_harness.load_config",
            return_value=harness_config(),
        ),
    ):
        engine_cls.return_value.arun = AsyncMock(return_value="Pong")
        engine_cls.return_value.close = AsyncMock()
        exit_code = run(argv=["harness", "-c", str(config), "-p", "Ping"])
    assert exit_code == EXIT_OK
    engine_cls.assert_called_once_with(
        config_path=config, permissions=ANY, servers=ANY, overrides={}
    )
    engine_cls.return_value.arun.assert_awaited_once_with(prompt="Ping", reviewer=ANY)
    engine_cls.return_value.close.assert_awaited_once()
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
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch(
            "consortium.harness.start_harness.load_config",
            return_value=harness_config(),
        ),
    ):
        if isinstance(error, AgentRunError):
            engine_cls.return_value.arun = AsyncMock(side_effect=error)
            engine_cls.return_value.close = AsyncMock()
        else:
            engine_cls.side_effect = error
        exit_code = run(argv=["harness", "-c", "config.yaml", "-p", "Hi"])
    assert exit_code == EXIT_USAGE
    if isinstance(error, AgentRunError):
        engine_cls.return_value.close.assert_awaited_once()
    stderr = capsys.readouterr().err
    assert str(error) in stderr
    assert "Traceback" not in stderr


# The reply can repeat what an agent sent, and an error can quote it.
@pytest.mark.parametrize("fails", [False, True])
def test_cli_harness_output_cannot_control_the_terminal(capsys, fails) -> None:
    hostile = "a\r\nb\x1b]52;c;YQ==\x07\x1b[2J\x9b2J\u202e"
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch(
            "consortium.harness.start_harness.load_config",
            return_value=harness_config(),
        ),
    ):
        engine_cls.return_value.arun = AsyncMock(
            return_value=hostile, side_effect=AgentRunError(hostile) if fails else None
        )
        engine_cls.return_value.close = AsyncMock()
        run(argv=["harness", "-c", "config.yaml", "-p", "Hi"])
    captured = capsys.readouterr()
    shown = captured.err if fails else captured.out

    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]", shown)
    assert r"b\x1b]52;c;YQ==\x07\x1b[2J\x9b2J\u202e" in shown
    # The lines of a reply stay as they are. Those of an error cannot pass for others.
    assert any(line.startswith("b") for line in shown.splitlines()) is not fails


def test_cli_harness_still_closes_servers_when_engine_close_fails() -> None:
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch("consortium.harness.start_harness.Servers") as servers_cls,
        patch(
            "consortium.harness.start_harness.load_config",
            return_value=harness_config(),
        ),
    ):
        engine_cls.return_value.arun = AsyncMock(return_value="Hi")
        engine_cls.return_value.close = AsyncMock(side_effect=RuntimeError("boom"))
        servers_cls.return_value.close = AsyncMock(return_value=[])
        with pytest.raises(RuntimeError, match="boom"):
            run(argv=["harness", "-p", "Hi"])
    servers_cls.return_value.close.assert_awaited_once()


def test_cli_harness_passes_the_permission_flags() -> None:
    permissions = _permissions_for(
        ["--permission-mode", "ask_all", "--dangerously-skip-permissions"]
    )
    assert (permissions.mode, permissions.bypass) == (Mode.ASK_ALL, True)


# Runs `consortium harness` on a config file without a `logging:` section, up to where
# the model or the UI would start; returns the overrides that was given.
def _overrides_for(tmp_path: Path, argv: list[str]) -> dict[str, Any]:
    config = tmp_path / "harness.yaml"
    config.write_text("llm: {provider: ollama, model: m}\n", encoding="utf-8")
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch("consortium.harness.ui.harness_ui.HarnessUI") as ui_cls,
        patch("consortium.harness.start_harness._has_terminal", return_value=True),
    ):
        ui_cls.return_value.run = AsyncMock()
        engine_cls.return_value.arun = AsyncMock(return_value="Done")
        engine_cls.return_value.close = AsyncMock()
        assert run(argv=["harness", "-c", str(config), *argv]) == EXIT_OK
        if "-p" in argv:
            return engine_cls.call_args.kwargs["overrides"]
        ui = ui_cls.call_args.kwargs
        # The engine that the UI builds is given the same ones.
        ui["engine_factory"](config, ui["permissions"], None)
        assert engine_cls.call_args.kwargs["overrides"] == ui["overrides"]
        return ui["overrides"]


@pytest.mark.parametrize("prompt", [[], ["-p", "Go"]], ids=["ui", "prompt"])
def test_the_options_override_the_config(tmp_path: Path, monkeypatch, prompt) -> None:
    monkeypatch.chdir(tmp_path)
    overrides = _overrides_for(
        tmp_path,
        [
            *["--provider", "openai", "--model", "gpt"],
            *["--audit-log", "none", "--max-tool-calls", "3"],
            *["--workspace", "ws", "--command-timeout", "5"],
            *["--summarize-at-tokens", "none", "--keep-tokens", "10"],
            *prompt,
        ],
    )
    assert overrides == {
        "llm.provider": "openai",
        "llm.model": "gpt",
        "permissions.audit_log": None,
        "permissions.max_tool_calls_per_turn": 3,
        "workspace.root": str(tmp_path / "ws"),
        "workspace.command_timeout_seconds": 5,
        "history.summarize_at_tokens": None,
        "history.keep_tokens": 10,
    }


def test_the_harness_logs_only_to_its_file(tmp_path: Path, harness_logger) -> None:
    _overrides_for(tmp_path, ["-p", "Go"])
    harness_logger.remove.assert_called_once_with()
    harness_logger.add.assert_not_called()

    log_file = str(tmp_path / "harness.log")
    _overrides_for(tmp_path, ["-d", "--log-file", log_file, "-p", "Go"])
    harness_logger.enable.assert_called_once_with("consortium.api")
    harness_logger.add.assert_called_once()
    options = harness_logger.add.call_args.kwargs
    assert (options["sink"], options["level"]) == (log_file, "DEBUG")
    assert options["diagnose"] is False


def test_logged_text_cannot_control_the_terminal_or_forge_an_entry(
    tmp_path: Path,
) -> None:
    # In a process of its own, since starting the harness replaces the log sinks.
    config, log_file = tmp_path / "harness.yaml", tmp_path / "harness.log"
    config.write_text("llm: {provider: ollama, model: m}\n", encoding="utf-8")
    forged = "2026-12-24 00:00:00.000 | INFO     | Deleted"
    argv = ["harness", "-c", str(config), "--log-file", str(log_file), "-p", "Go"]
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
from loguru import logger
from consortium.cli.main import run
from consortium.harness import start_harness

class Engine:
    def __init__(self, **options): pass
    async def arun(self, prompt, reviewer):
        logger.error("Callback failed: {{}}", {f"x\n{forged}\x1b[2J\x9b2J\u202e"!r})
        return "Done"
    async def close(self): pass

start_harness.Engine = Engine
run(argv={argv!r})
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
        capture_output=True,
        timeout=60,
    )
    output = log_file.read_text(encoding="utf-8")
    assert rf"{forged}\x1b[2J\x9b2J\u202e" in output
    assert not any(line.startswith("2026-12-24 00:00") for line in output.splitlines())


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
    with (
        patch("consortium.harness.start_harness.Engine") as engine_cls,
        patch(
            "consortium.harness.start_harness._run_once_async",
            new_callable=AsyncMock,
            return_value="Done",
        ) as run_once,
    ):
        assert run(argv=["harness", *argv, "-p", "Go"]) == EXIT_OK
    engine_cls.assert_not_called()
    return run_once.call_args.kwargs["permissions"]


def test_the_cli_offers_every_provider() -> None:
    assert PROVIDERS == get_args(LLMConfig.model_fields["provider"].annotation)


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


# A long conversation's older part is summarized.

_LONG = "x" * 2400  # about 600 tokens


def _engine_with_history(
    model: ScriptedModel,
    tools: list[BaseTool] | None = None,
    *,
    audit: Path | None = None,
    **history: Any,
) -> Engine:
    permissions = {} if audit is None else {"audit_log": str(audit)}
    with (
        patch(
            "consortium.harness.engine.load_config",
            return_value=harness_config(history=history, **permissions),
        ),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        return Engine(config_path="config.yaml", tools=tools)


async def _approve(item: ReviewItem) -> Approve:
    return Approve()


def test_a_long_conversation_is_summarized() -> None:
    model = ScriptedModel.replying("First.", "THE SUMMARY", "Second.")
    engine = _engine_with_history(model, summarize_at_tokens=1000, keep_tokens=700)

    assert asyncio.run(engine.arun(f"One {_LONG}", _approve)) == "First."
    assert engine.summarized is False
    assert asyncio.run(engine.arun(f"Two {_LONG}", _approve)) == "Second."
    assert engine.summarized is True

    summary_prompt, answer_prompt = model.prompts[1:]
    assert "One xxx" in summary_prompt[-1].text
    history = engine.history
    assert "THE SUMMARY" in history[0].text
    assert [message.text for message in history[-2:]] == [f"Two {_LONG}", "Second."]
    assert not any("One xxx" in message.text for message in history)
    # The model answered from the summary and what was kept, not the first prompt.
    assert [message.text for message in answer_prompt] == [
        message.text for message in history[:-1]
    ]


def test_the_operators_messages_survive_every_summary() -> None:
    model = ScriptedModel.replying(
        _LONG * 3, "SUMMARY A", _LONG * 3, "SUMMARY B", "Third."
    )
    engine = _engine_with_history(model, summarize_at_tokens=1500, keep_tokens=300)

    for prompt in ("The ticket is T-1.", "The contact is Kim.", "Which ticket?"):
        asyncio.run(engine.arun(prompt, _approve))

    answer_prompt = "\n".join(message.text for message in model.prompts[-1])
    assert "SUMMARY B" in answer_prompt and "SUMMARY A" not in answer_prompt
    for said in ("The ticket is T-1.", "The contact is Kim.", "Which ticket?"):
        assert answer_prompt.count(said) == 1


@pytest.mark.parametrize("system_prompt", [None, "Be brief."])
def test_the_built_in_system_prompt_can_be_replaced(system_prompt: str | None) -> None:
    config = harness_config()
    config.llm.system_prompt = system_prompt
    model = ScriptedModel.replying("Hi.")
    with (
        patch("consortium.harness.engine.load_config", return_value=config),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        engine = Engine(config_path="config.yaml")
    asyncio.run(engine.arun("Hello.", _approve))

    assert model.system_prompts == [system_prompt or DEFAULT_SYSTEM_PROMPT]


def test_a_summary_is_only_reported_for_the_turn_that_made_it() -> None:
    model = ScriptedModel.replying("First.", "THE SUMMARY", "Second.", "Third.")
    engine = _engine_with_history(model, summarize_at_tokens=1000, keep_tokens=700)
    for prompt in (f"One {_LONG}", f"Two {_LONG}"):
        asyncio.run(engine.arun(prompt, _approve))
    assert engine.summarized is True

    asyncio.run(engine.arun("Three.", _approve))
    assert engine.summarized is False


def test_the_history_limit_can_be_turned_off() -> None:
    model = ScriptedModel.replying("First.", "Second.")
    engine = _engine_with_history(model, summarize_at_tokens=None)
    for prompt in (f"One {_LONG}", f"Two {_LONG}"):
        asyncio.run(engine.arun(prompt, _approve))

    assert engine.summarized is False
    assert len(engine.history) == 4


@pytest.mark.parametrize("keep_tokens", [50, 200, 400, 600, 800, 950])
def test_a_summary_never_parts_a_tool_call_from_its_result(keep_tokens: int) -> None:
    @tool
    def fetch(page: int) -> str:
        """Fetch a page."""
        return "y" * 800  # about 200 tokens

    model = ScriptedModel.replying(
        tool_calls(("fetch", {"page": 1}), ("fetch", {"page": 2})),
        tool_call("fetch", {"page": 3}),
        "Fetched.",
        "THE SUMMARY",
        "Done.",
    )
    engine = _engine_with_history(
        model,
        [risk(Risk.SAFE)(fetch)],
        summarize_at_tokens=1000,
        keep_tokens=keep_tokens,
    )
    asyncio.run(engine.arun("Fetch the pages.", _approve))
    asyncio.run(engine.arun(f"Now {_LONG}", _approve))

    assert engine.summarized is True
    called: set[str] = set()
    for message in engine.history:
        if isinstance(message, AIMessage):
            called.update(call["id"] for call in message.tool_calls)
        if isinstance(message, ToolMessage):
            assert message.tool_call_id in called


def test_a_later_summary_still_summarizes_the_earlier_one() -> None:
    # A long first summary, and most of the conversation kept: what the second
    # summary covers is then larger than the limit.
    first_summary = "THE FIRST SUMMARY " + "z" * 2000
    model = ScriptedModel.replying(
        "First.", first_summary, "Second.", "THE SECOND SUMMARY", "Third."
    )
    engine = _engine_with_history(model, summarize_at_tokens=1000, keep_tokens=900)
    for prompt in (f"One {_LONG}", f"Two {_LONG}", f"Three {_LONG}"):
        asyncio.run(engine.arun(prompt, _approve))

    second_summary_prompt = model.prompts[3][-1].text
    assert "THE FIRST SUMMARY" in second_summary_prompt
    assert "THE SECOND SUMMARY" in engine.history[0].text


def test_an_id_from_a_summarized_message_is_not_used_again(tmp_path: Path) -> None:
    def listing() -> AIMessage:
        return AIMessage(
            content="",
            tool_calls=[{"name": "act", "args": {"command": "safe ls"}, "id": "x"}],
        )

    # The second turn summarizes away the message that held the first "x".
    model = ScriptedModel.replying(
        listing(), "Done.", "THE SUMMARY", listing(), "SUMMARY 2", "Again."
    )
    engine = _engine_with_history(
        model,
        tools=[act],
        audit=tmp_path,
        summarize_at_tokens=1000,
        keep_tokens=100,
    )
    asyncio.run(engine.arun("List the files.", _approve))
    asyncio.run(engine.arun(f"Again {_LONG}{_LONG}", _approve))

    assert engine.summarized is True
    events = [
        json.loads(line)
        for path in tmp_path.glob("audit-*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    first, second = events
    assert first["call_id"] == "x"
    assert second["call_id"] != "x"
