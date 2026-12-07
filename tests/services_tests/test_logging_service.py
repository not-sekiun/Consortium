import io
import sys

import pytest
from loguru import logger
from pydantic import SecretStr

from consortium.server.exceptions.service_exceptions.logging_service_exceptions import (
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


# ---------------------------------------------------------------------------
# add_sink
# ---------------------------------------------------------------------------


def test_add_sink_returns_int_handler_id():
    service = LoggingService()
    handler_id = service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")
    assert isinstance(handler_id, int)


def test_add_sink_stores_correct_sink_info():
    service = LoggingService()
    sink = io.StringIO()
    service.add_sink(sink=sink, level="DEBUG", label="test")
    sinks = service.get_all_sinks()
    assert len(sinks) == 1
    info = sinks[0]
    assert info.label == "test"
    assert info.sink is sink
    assert info.level == "DEBUG"
    assert info.is_server_default is False


def test_add_sink_duplicate_label_raises():
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")
    with pytest.raises(SinkLabelAlreadyExistsError, match="already registered"):
        service.add_sink(sink=io.StringIO(), level="INFO", label="test")


def test_add_sink_invalid_level_raises_sink_configuration_error():
    service = LoggingService()
    with pytest.raises(SinkConfigurationError):
        service.add_sink(sink=io.StringIO(), level="NOT_A_REAL_LEVEL", label="test")


def test_add_sink_server_default_flag_stored():
    service = LoggingService()
    service.add_sink(
        sink=io.StringIO(), level="INFO", label="default", is_server_default=True
    )
    assert service.get_all_sinks()[0].is_server_default is True


def test_add_sink_kwargs_stored_in_sink_info():
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="WARNING", label="test", colorize=False)
    info = service.get_all_sinks()[0]
    assert info.sink_kwargs["level"] == "WARNING"
    assert info.sink_kwargs["colorize"] is False


# ---------------------------------------------------------------------------
# remove_sink
# ---------------------------------------------------------------------------


def test_remove_sink_removes_from_registry():
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")
    service.remove_sink("test")
    assert service.get_all_sinks() == []


def test_remove_sink_unknown_label_raises():
    service = LoggingService()
    with pytest.raises(SinkNotFoundError):
        service.remove_sink("nonexistent")


# ---------------------------------------------------------------------------
# get_sinks
# ---------------------------------------------------------------------------


def test_get_sinks_returns_all_registered():
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="a")
    service.add_sink(sink=io.StringIO(), level="INFO", label="b")
    labels = {info.label for info in service.get_all_sinks()}
    assert labels == {"a", "b"}


def test_get_sinks_returns_empty_when_none_added():
    service = LoggingService()
    assert service.get_all_sinks() == []


# ---------------------------------------------------------------------------
# modify_sink
# ---------------------------------------------------------------------------


def test_modify_sink_updates_level():
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")
    service.modify_sink("test", level="WARNING")
    info = service.get_all_sinks()[0]
    assert info.level == "WARNING"
    assert info.sink_kwargs["level"] == "WARNING"


def test_modify_sink_changes_sink_target():
    service = LoggingService()
    old_sink = io.StringIO()
    new_sink = io.StringIO()
    service.add_sink(sink=old_sink, level="DEBUG", label="test")
    service.modify_sink("test", sink=new_sink)
    info = service.get_all_sinks()[0]
    assert info.sink is new_sink


def test_modify_sink_preserves_unmodified_kwargs():
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test", colorize=False)
    service.modify_sink("test", level="INFO")
    info = service.get_all_sinks()[0]
    assert info.sink_kwargs.get("colorize") is False
    assert info.sink_kwargs["level"] == "INFO"


def test_modify_sink_successive_calls_layer_correctly():
    # Each modify_sink must build on the previous state, not reset to the original.
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")
    service.modify_sink("test", level="INFO")
    service.modify_sink("test", level="WARNING")
    assert service.get_all_sinks()[0].level == "WARNING"


def test_modify_sink_unknown_label_raises():
    service = LoggingService()
    with pytest.raises(SinkNotFoundError):
        service.modify_sink("nonexistent", level="INFO")


def test_modify_sink_handler_id_changes_after_modify():
    # loguru assigns a new int on each logger.add() call; after modify the old ID is gone.
    service = LoggingService()
    service.add_sink(sink=io.StringIO(), level="DEBUG", label="test")
    original_id = service.get_all_sinks()[0].handler_id
    service.modify_sink("test", level="INFO")
    new_id = service.get_all_sinks()[0].handler_id
    assert new_id != original_id


def test_modify_sink_rollback_on_rebuild_failure_restores_original_sink():
    # Forcing logger.add to fail during the rebuild (an invalid level string) must
    # raise the typed configuration error while restoring the sink to its previous,
    # working configuration rather than leaving it removed.
    service = LoggingService()
    sink = io.StringIO()
    service.add_sink(sink=sink, level="DEBUG", label="test")

    with pytest.raises(SinkConfigurationError):
        service.modify_sink("test", level="NOT_A_REAL_LEVEL")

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
# configure_default_logging
# ---------------------------------------------------------------------------


def test_configure_default_logging_registers_stdout_as_server_default():
    service = LoggingService()
    config = LoggingConfigModel(
        level="DEBUG", log_file=None, rotation=None, retention=None, colorize=False
    )
    service.configure_default_logging(config)
    sinks = {info.label: info for info in service.get_all_sinks()}
    assert "stdout" in sinks
    assert sinks["stdout"].is_server_default is True
    assert sinks["stdout"].sink is sys.stdout


def test_configure_default_logging_no_file_sink_when_log_file_is_none():
    service = LoggingService()
    config = LoggingConfigModel(
        level="INFO", log_file=None, rotation=None, retention=None, colorize=False
    )
    service.configure_default_logging(config)
    labels = {info.label for info in service.get_all_sinks()}
    assert "file" not in labels


def test_configure_default_logging_registers_file_sink_as_server_default(tmp_path):
    service = LoggingService()
    log_path = str(tmp_path / "test.log")
    config = LoggingConfigModel(
        level="INFO",
        log_file=log_path,
        rotation=None,
        retention=None,
        colorize=False,
    )
    service.configure_default_logging(config)
    sinks = {info.label: info for info in service.get_all_sinks()}
    assert "file" in sinks
    assert sinks["file"].is_server_default is True


def test_configure_default_logging_respects_level():
    service = LoggingService()
    config = LoggingConfigModel(
        level="ERROR", log_file=None, rotation=None, retention=None, colorize=False
    )
    service.configure_default_logging(config)
    assert service.get_all_sinks()[0].level == "ERROR"


# ---------------------------------------------------------------------------
# Log format injection
# ---------------------------------------------------------------------------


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


def test_configure_default_logging_warns_when_log_secrets_enabled():
    service = LoggingService()
    config = LoggingConfigModel(
        level="INFO",
        log_file=None,
        rotation=None,
        retention=None,
        colorize=False,
        log_secrets=True,
    )

    warnings = []
    handler_id = logger.add(
        lambda message: warnings.append(message.record),
        level="WARNING",
        filter=lambda record: "log_secrets is enabled" in record["message"],
    )
    try:
        service.configure_default_logging(config)
    finally:
        logger.remove(handler_id)

    assert any("log_secrets is enabled" in record["message"] for record in warnings)


def test_configure_default_logging_writes_log_secrets_warning_to_log_file(tmp_path):
    log_file = tmp_path / "server.log"
    service = LoggingService()
    config = LoggingConfigModel(
        level="INFO",
        log_file=str(log_file),
        rotation=None,
        retention=None,
        colorize=False,
        log_secrets=True,
    )

    service.configure_default_logging(config)
    service.remove_all_sinks()

    assert "log_secrets is enabled" in log_file.read_text(encoding="utf-8")
