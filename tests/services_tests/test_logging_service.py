import io
import pathlib
import re
import subprocess
import sys

import pytest
from loguru import logger
from pydantic import SecretStr

from consortium.framework.service_exceptions.logging_service_exceptions import (
    SinkConfigurationError,
    SinkLabelAlreadyExistsError,
    SinkNotFoundError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.services.logging_service import LoggingService


@pytest.fixture(autouse=True)
def clean_loguru():
    # LoggingService.__init__ calls logger.remove() at the start, but we also clean up
    # after each test so stale handlers never bleed into the next test.
    yield
    logger.remove()


def _log(level: str, message: str) -> None:
    logger.bind(logger_name="test", logger_type=None).log(level, message)


# ---------------------------------------------------------------------------
# Sinks
# ---------------------------------------------------------------------------


def test_sinks_receive_messages_at_their_level_until_removed():
    service = LoggingService()
    debug, warning = io.StringIO(), io.StringIO()
    handler_id = service.add_sink(sink=debug, level="DEBUG", label="debug")
    service.add_sink(
        sink=warning,
        level="WARNING",
        label="warning",
        is_server_default=True,
        colorize=False,
    )

    assert isinstance(handler_id, int)
    assert [
        (info.label, info.sink, info.level, info.is_server_default)
        for info in service.get_all_sinks()
    ] == [("debug", debug, "DEBUG", False), ("warning", warning, "WARNING", True)]
    assert service.get_sink("warning").sink is warning

    _log("INFO", "info message")
    _log("WARNING", "warning message")
    assert "info message" in debug.getvalue()
    assert "info message" not in warning.getvalue()
    assert "warning message" in warning.getvalue()

    service.remove_sink("debug")
    _log("INFO", "after removal")
    assert "after removal" not in debug.getvalue()
    assert [info.label for info in service.get_all_sinks()] == ["warning"]


@pytest.mark.parametrize(
    ("operation", "error"),
    [
        ("add duplicate", SinkLabelAlreadyExistsError),
        ("add invalid level", SinkConfigurationError),
        ("remove unknown", SinkNotFoundError),
        ("get unknown", SinkNotFoundError),
        ("modify unknown", SinkNotFoundError),
    ],
)
def test_sink_operations_that_cannot_apply_are_errors(operation, error):
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")

    with pytest.raises(error):
        if operation == "add duplicate":
            service.add_sink(sink=io.StringIO(), level="INFO", label="test")
        elif operation == "add invalid level":
            service.add_sink(sink=io.StringIO(), level="NOT_A_LEVEL", label="other")
        elif operation == "remove unknown":
            service.remove_sink("nonexistent")
        elif operation == "get unknown":
            service.get_sink("nonexistent")
        else:
            service.update_sink("nonexistent", level="INFO")


def test_modifying_a_sink_layers_on_its_current_configuration():
    service = LoggingService()
    old_sink, new_sink = io.StringIO(), io.StringIO()
    service.add_sink(sink=old_sink, level="DEBUG", label="test", colorize=False)

    service.update_sink("test", level="INFO")
    service.update_sink("test", sink=new_sink)
    service.update_sink("test", level="WARNING")
    _log("INFO", "info message")
    _log("WARNING", "warning message")

    info = service.get_all_sinks()[0]
    assert (info.sink, info.level) == (new_sink, "WARNING")
    assert old_sink.getvalue() == ""
    assert "info message" not in new_sink.getvalue()
    # colorize=False from the original add still applies: no ANSI escapes.
    assert "warning message" in new_sink.getvalue()
    assert "\x1b[" not in new_sink.getvalue()


def test_update_sink_rollback_on_rebuild_failure_restores_original_sink():
    # Forcing logger.add to fail during the rebuild (an invalid level string) must
    # raise the typed configuration error while restoring the sink to its previous,
    # working configuration rather than leaving it removed.
    service = LoggingService()
    sink = io.StringIO()
    service.add_sink(sink=sink, level="DEBUG", label="test")

    with pytest.raises(SinkConfigurationError):
        service.update_sink("test", level="NOT_A_REAL_LEVEL")

    info = service.get_all_sinks()[0]
    # The sink is still registered under its original configuration, not stale: its
    # handler_id must match whatever loguru actually has registered right now, which
    # is not necessarily the pre-modify ID since the rollback re-adds the handler.
    assert info.level == "DEBUG"
    assert info.sink is sink

    logger.bind(logger_name="test", logger_type=None).info("still logging")
    assert "still logging" in sink.getvalue()

    # The restored handler_id must be live in loguru (not the stale, already-removed
    # ID from before the rebuild attempt), otherwise a later remove_sink would raise
    # StaleSinkHandlerError.
    service.remove_sink("test")
    assert service.get_all_sinks() == []


# ---------------------------------------------------------------------------
# configure_defaults
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("log_file", [False, True])
def test_default_logging_writes_to_stdout_and_any_log_file_at_its_level(
    tmp_path, log_file
):
    service = LoggingService()
    service.configure_defaults(
        LoggingConfigModel(
            level="ERROR",
            log_file=str(tmp_path / "test.log") if log_file else None,
            rotation=None,
            retention=None,
        ),
        color=False,
    )

    sinks = {info.label: info for info in service.get_all_sinks()}
    assert set(sinks) == ({"stdout", "file"} if log_file else {"stdout"})
    assert sinks["stdout"].sink is sys.stdout
    assert all(info.is_server_default for info in sinks.values())
    assert {info.level for info in sinks.values()} == {"ERROR"}


# ---------------------------------------------------------------------------
# Log format injection
# ---------------------------------------------------------------------------


# Anyone can choose the username of a failed login or the path of a request. Neither may
# control the operator's terminal or make up a log entry.
@pytest.mark.parametrize("log_variables", [False, True])
@pytest.mark.parametrize("raised", [False, True])
@pytest.mark.parametrize("colors", [False, True])
def test_logged_text_cannot_control_the_terminal_or_forge_an_entry(
    colors, raised, log_variables, tmp_path
):
    log_file = tmp_path / "server.log"
    service = LoggingService()
    service.configure_defaults(
        LoggingConfigModel(
            level="INFO", log_file=str(log_file), log_traceback_variables=log_variables
        ),
        color=False,
    )
    forged = "2026-12-24T00:00:00.000Z INFO     Server: Deleted user account 'admin'"
    hostile = f"x\r\n{forged}\x1b]0;owned\x07\x9b2J\tend\u202e\ud800"
    log = logger.bind(logger_name="agent\x1b[2J")

    if raised:
        # An exception can quote what an agent sent, and so can the one that caused it.
        try:
            try:
                raise ValueError(hostile)
            except ValueError as exc:
                raise OSError(hostile) from exc
        except OSError as exc:
            log.opt(colors=colors, exception=exc).error("Listener failed")
    else:
        log.opt(colors=colors).info("Failed login: {}", hostile)
    service.remove_all_sinks()

    output = log_file.read_text(encoding="utf-8")
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]", output)
    assert "agent\\x1b[2J" in output
    # A file could not hold the last one, and the whole entry would be missing.
    escaped = "\\x1b]0;owned\\x07\\x9b2J\tend\\u202e\\ud800"
    assert output.count(f"{forged}{escaped}") == (2 if raised else 1)
    assert not any(line.startswith("2026-12-24T00:00") for line in output.splitlines())


def test_bound_logger_name_is_emitted_literally_not_parsed():
    # A logger name is attacker-influenceable, so loguru placeholders or colour markup
    # in it must be emitted literally rather than parsed out of the format template.
    service = LoggingService()
    stream = io.StringIO()
    service.add_sink(sink=stream, level="DEBUG", label="capture", colorize=False)

    injected_name = "{message} <red>x</red>"
    logger.bind(logger_name=injected_name).info("real message")

    output = stream.getvalue()
    assert injected_name in output
    assert "real message" in output


# ---------------------------------------------------------------------------
# Secret redaction gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["session-id", SecretStr("session-id")])
def test_secret_masks_with_secretstr_by_default(value):
    service = LoggingService()
    masked = service.secret(value=value)
    assert isinstance(masked, SecretStr)
    assert masked.get_secret_value() == "session-id"
    assert f"Session '{masked}'" == "Session '**********'"


@pytest.mark.parametrize("value", ["session-id", SecretStr("session-id")])
def test_secret_returns_plain_value_when_log_secrets_enabled(value):
    service = LoggingService()
    service.logging_config = LoggingConfigModel(log_secrets=True)
    assert service.secret(value=value) == "session-id"


def test_secret_is_masked_in_a_loguru_message():
    service = LoggingService()
    captured: list[str] = []
    sink_id = logger.add(lambda message: captured.append(str(message)), level="DEBUG")
    try:
        logger.debug("Session '{}'", service.secret(value="session-id"))
    finally:
        logger.remove(sink_id)
    assert "Session '**********'" in "".join(captured)
    assert "session-id" not in "".join(captured)


@pytest.mark.parametrize("color", [False, True])
def test_configure_defaults_colors_the_terminal_only(color, tmp_path, capsys):
    log_file = tmp_path / "server.log"
    service = LoggingService()

    service.configure_defaults(LoggingConfigModel(log_file=str(log_file)), color=color)
    logger.bind(logger_name="Test").error("message")
    service.remove_all_sinks()

    assert ("\x1b[" in capsys.readouterr().out) == color
    logged = log_file.read_text(encoding="utf-8")
    assert "message" in logged
    assert "\x1b[" not in logged


def test_configure_defaults_warns_when_log_secrets_enabled():
    service = LoggingService()
    config = LoggingConfigModel(
        level="INFO",
        log_file=None,
        rotation=None,
        retention=None,
        log_secrets=True,
    )

    warnings = []
    handler_id = logger.add(
        lambda message: warnings.append(message.record),
        level="WARNING",
        filter=lambda record: "log_secrets is enabled" in record["message"],
    )
    try:
        service.configure_defaults(config, color=False)
    finally:
        logger.remove(handler_id)

    assert any("log_secrets is enabled" in record["message"] for record in warnings)


def test_configure_defaults_writes_log_secrets_warning_to_log_file(tmp_path):
    log_file = tmp_path / "server.log"
    service = LoggingService()
    config = LoggingConfigModel(
        level="INFO",
        log_file=str(log_file),
        rotation=None,
        retention=None,
        log_secrets=True,
    )

    service.configure_defaults(config, color=False)
    service.remove_all_sinks()

    assert "log_secrets is enabled" in log_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("enabled", [False, True])
def test_tracebacks_show_variables_only_when_enabled(enabled, tmp_path):
    log_file = tmp_path / "server.log"
    service = LoggingService()
    # DEBUG, which must not turn the variables on by itself.
    service.configure_defaults(
        LoggingConfigModel(
            level="DEBUG", log_file=str(log_file), log_traceback_variables=enabled
        ),
        color=False,
    )
    # A sink added later, as an extension does, follows the setting too.
    added = io.StringIO()
    service.add_sink(sink=added, level="DEBUG", label="added", colorize=False)

    def authenticate(password):
        raise OSError("connection refused")

    password = "hunter2"
    try:
        authenticate(password)
    except OSError:
        logger.exception("Login failed")
    service.remove_all_sinks()

    for output in (log_file.read_text(encoding="utf-8"), added.getvalue()):
        assert "authenticate(password)" in output
        assert "OSError: connection refused" in output
        assert ("hunter2" in output) is enabled
        assert ("log_traceback_variables is enabled" in output) is (
            enabled and output != added.getvalue()
        )


def test_services_started_before_logging_is_configured_log_in_the_server_format(
    tmp_path,
):
    # `build_server_services` constructs services that log as they start, before and
    # while it configures logging. None of that may reach loguru's default stderr
    # handler unformatted: every line must come out of the configured sinks, which
    # start with the timestamp and level. A fresh interpreter keeps loguru's default
    # handler in place, as it is when the server starts.
    log_path = tmp_path / "startup.log"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
from pathlib import Path
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server_services import build_server_services
build_server_services(
    server_config=ServerConfigModel(),
    logging_config=LoggingConfigModel(
        level='DEBUG', log_file={str(log_path)!r}
    ),
    log_color=False,
    server_data_directory=Path({str(tmp_path / "data")!r}),
)
""",
        ],
        cwd=pathlib.Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    for content in (result.stdout, log_path.read_text(encoding="utf-8")):
        lines = content.splitlines()
        assert any("Paths Service" in line for line in lines), content
        for line in lines:
            assert re.match(r"\d{4}-\d{2}-\d{2}T\S+ [A-Z]+\b", line), line
