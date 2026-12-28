import pathlib
import sys
import traceback
from collections.abc import Callable
from typing import Any

from loguru import logger
from pydantic import SecretStr

from consortium.framework._core.logger_type import (
    LoggerType,
)
from consortium.framework.service_exceptions.logging_service_exceptions import (
    SinkConfigurationError,
    SinkFileSystemError,
    SinkLabelAlreadyExistsError,
    SinkNotFoundError,
    StaleSinkHandlerError,
)
from consortium.framework.services.logging_service import (
    LoggingServiceProtocol,
    SinkInfo,
)
from consortium.server.models.logging_models import (
    LoggingConfigModel,
)
from consortium.server.utils.filesystem_utils import wrap_filesystem_errors
from consortium.terminal.text import escape_message

# Sentinel used to distinguish "not passed" from None in update_sink's sink argument.
# TODO: Transition to using Sentinel() in python 3.15
_UNSET = object()


class LoggingService(LoggingServiceProtocol):
    def __init__(self):
        logger.remove()  # Remove all default loggers.
        # What is logged can come from anyone, such as the username of a failed login.
        logger.configure(
            patcher=lambda record: record.update(
                message=escape_message(record["message"])
            )
        )

        self._sinks: dict[str, SinkInfo] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self.logging_config = LoggingConfigModel()
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Logging Service"

    def __repr__(self) -> str:
        return "LoggingService()"

    def secret(self, value: str | SecretStr) -> str | SecretStr:
        if self.logging_config.log_secrets:
            return value.get_secret_value() if isinstance(value, SecretStr) else value
        return value if isinstance(value, SecretStr) else SecretStr(value)

    def _log_formatter(self, record) -> str:
        logger_type_to_color_str_map = {
            LoggerType.LISTENER_LOGGER: "<bold><blue>",
            LoggerType.AGENT_LOGGER: "<bold><red>",
            LoggerType.AGENT_TASK_LOGGER: "<bold><red>",
            LoggerType.AGENT_GENERATOR_LOGGER: "<bold><green>",
            LoggerType.EVENT_HOOK_LOGGER: "<bold><yellow>",
            LoggerType.PLUGIN_LOGGER: "<bold><cyan>",
            LoggerType.REST_API_LOGGER: "<bold><magenta>",
            LoggerType.WEBSOCKET_EVENTS_API_LOGGER: "<bold><magenta>",
            LoggerType.SERVICE_LOGGER: "<bold><magenta>",
            LoggerType.SERVER_LOGGER: "<bold><magenta>",
        }

        logger_type = record["extra"].get("logger_type")

        if not logger_type:
            color = "<dim><white>"
        else:
            color = logger_type_to_color_str_map.get(logger_type, "<dim><white>")

        logger_name = record["extra"].get("logger_name") or record["name"]

        # logger_name is stored back on the record and referenced as a field rather than
        # concatenated into the template, so that "{...}" or "<tag>" in a logger name is
        # emitted literally instead of being parsed as a loguru placeholder or colour
        # markup. The key is always set here, so referencing it never raises a KeyError
        # when logging without a bound logger_name. Can't use an f-string because of the
        # loguru syntax, and the trailing newline is required for formatter functions.
        # A name can be made up of what an agent or operator sent, as a message can.
        record["extra"]["_resolved_logger_name"] = escape_message(str(logger_name))
        # Not Loguru's `{exception}`: the message of an exception can quote what an agent
        # sent, and Loguru has coloured it by the time it is text that can be escaped.
        record["extra"]["_traceback"] = ""
        if record["exception"] is not None:
            lines = traceback.TracebackException(
                *record["exception"],
                capture_locals=self.logging_config.log_traceback_variables,
            ).format()
            text = escape_message("".join(lines).rstrip("\n"))
            record["extra"]["_traceback"] = f"    {text}\n"
        return (
            "<dim><white>{time:YYYY-MM-DDTHH:mm:ss.SSSZ}</></> <level>{level:<8}</> "
            + color
            + "{extra[_resolved_logger_name]}"
            + "</></>: {message}\n{extra[_traceback]}"
        )

    def _add_sink_to_loguru(
        self,
        sink: Any,
        sink_kwargs: dict,
        label: str,
        operation: str,
    ) -> int:
        # Shared by add_sink and by update_sink's rebuild and rollback steps. loguru
        # raises OSError only when `sink` is a file path it cannot open, and raises
        # ValueError or TypeError for every other configuration problem (an invalid
        # level, filter, or format string, or a keyword argument of the wrong type).
        # The filesystem check only wraps the call when `sink` is actually a path:
        # a stream or callable sink is not opened by loguru, so an OSError raised by
        # calling it later is not a sink configuration problem this service can
        # explain.
        try:
            if isinstance(sink, (str, pathlib.Path)):
                with wrap_filesystem_errors(
                    SinkFileSystemError, operation=operation, path=str(sink)
                ):
                    return logger.add(sink, **sink_kwargs)
            return logger.add(sink, **sink_kwargs)
        except (ValueError, TypeError) as exc:
            raise SinkConfigurationError(
                operation=operation,
                label=label,
                underlying_error=f"{type(exc).__name__}: {exc}",
            ) from exc

    def add_sink(
        self,
        sink: Any,
        level: str,
        label: str,
        format: str | Callable[[Any], str] | None = None,
        is_server_default: bool = False,
        **kwargs,
    ) -> int:
        # Checked before `loguru.logger.add` is ever called to avoid silent
        # double-registration under one label.
        if label in self._sinks:
            raise SinkLabelAlreadyExistsError(label=label)

        if format is None:
            format = self._log_formatter

        # Consolidate all logger.add() params so update_sink can reconstruct faithfully.
        # Loguru turns `diagnose` on by default, which prints the value of every variable
        # on a traceback's lines, such as a password passed to a service method.
        sink_kwargs = {
            "level": level,
            "format": format,
            "diagnose": self.logging_config.log_traceback_variables,
            **kwargs,
        }
        handler_id = self._add_sink_to_loguru(
            sink=sink, sink_kwargs=sink_kwargs, label=label, operation="add the sink"
        )
        self._sinks[label] = SinkInfo(
            handler_id=handler_id,
            sink=sink,
            level=level,
            label=label,
            is_server_default=is_server_default,
            sink_kwargs=sink_kwargs,
        )
        return handler_id

    def remove_sink(self, label: str) -> None:
        if label not in self._sinks:
            raise SinkNotFoundError._during_removal(label=label)
        sink_info = self._sinks.pop(label)
        try:
            logger.remove(sink_info.handler_id)
        except ValueError as exc:
            raise StaleSinkHandlerError(
                operation="remove the sink",
                label=label,
                handler_id=sink_info.handler_id,
                underlying_error=f"{type(exc).__name__}: {exc}",
            ) from exc

    def remove_all_sinks(self) -> None:
        for label in list(self._sinks.keys()):
            self.remove_sink(label)

    def update_sink(self, label: str, sink: Any = _UNSET, **overrides) -> None:
        # Loguru has no update API so we tear down the existing handler and rebuild it
        # with the merged kwargs. sink_kwargs on SinkInfo is kept up to date so
        # successive update_sink calls layer correctly.
        if label not in self._sinks:
            raise SinkNotFoundError._during_modification(label=label)

        info = self._sinks[label]
        try:
            logger.remove(info.handler_id)
        except ValueError as exc:
            raise StaleSinkHandlerError(
                operation="update the sink",
                label=label,
                handler_id=info.handler_id,
                underlying_error=f"{type(exc).__name__}: {exc}",
            ) from exc

        new_sink = info.sink if sink is _UNSET else sink
        new_kwargs = {**info.sink_kwargs, **overrides}

        try:
            new_handler_id = self._add_sink_to_loguru(
                sink=new_sink,
                sink_kwargs=new_kwargs,
                label=label,
                operation="update the sink",
            )
        except (SinkConfigurationError, SinkFileSystemError) as exc:
            # The old handler is already gone from loguru at this point, so leaving
            # things as they are would silently stop the sink from emitting logs
            # while it stayed registered here under a stale handler_id. Re-add it
            # with its previous configuration so logging keeps working, then still
            # raise the original error: the caller asked to update the sink and needs
            # to know that failed, even though the sink itself is fine.
            try:
                restored_handler_id = self._add_sink_to_loguru(
                    sink=info.sink,
                    sink_kwargs=info.sink_kwargs,
                    label=label,
                    operation="restore the sink after a failed modification",
                )
            except (SinkConfigurationError, SinkFileSystemError) as rollback_exc:
                # The rollback failed too (for example, the previous config's log
                # file directory was deleted out from under it). There is no
                # configuration left that this service can register for `label`, so
                # bookkeeping for it is dropped rather than kept pointing at a
                # handler_id that no longer exists in loguru. The rollback failure is
                # logged here since nothing else observes it, and the ORIGINAL error
                # (`exc`) is still what gets raised to the caller, chained onto the
                # rollback failure with `from` so both are visible in the traceback:
                # masking `exc` behind the rollback failure would hide the reason the
                # modification itself failed, which is what the caller actually asked
                # about.
                del self._sinks[label]
                self._logger.error(
                    "Failed to roll back sink '{}' to its previous configuration "
                    "after a failed modification. The sink is no longer registered "
                    "with loguru. {}: {}",
                    label,
                    type(rollback_exc).__name__,
                    rollback_exc,
                )
                raise exc from rollback_exc
            info.handler_id = restored_handler_id
            raise exc

        info.handler_id = new_handler_id
        info.sink = new_sink
        info.level = new_kwargs.get("level", info.level)
        info.sink_kwargs = new_kwargs

    def get_sink(self, label: str) -> SinkInfo:
        if label not in self._sinks:
            raise SinkNotFoundError._during_lookup(label=label)
        return self._sinks[label]

    def get_all_sinks(self) -> list[SinkInfo]:
        return list(self._sinks.values())

    def configure_defaults(
        self, logging_config: LoggingConfigModel, color: bool
    ) -> None:
        """Configures default log level colors and registers the server's default
        sinks.

        Sets display colors for each log level and adds a `stdout` sink. A file sink is
        also added when `logging_config.log_file` is not `None`.

        Args:
            logging_config: The logging configuration model specifying the log level,
                and optional log file path, rotation policy, and retention policy.
            color: Whether to color the output of the `stdout` sink.

        Raises:
            StaleSinkHandlerError: If a stale handler ID is encountered while removing
                the existing server-default sinks (raised via `remove_sink`).
            SinkLabelAlreadyExistsError: If the `stdout` or `file` label collides with
                an already-registered non-default sink (raised via `add_sink`).
            SinkConfigurationError: If `loguru.logger.add` rejects a sink
                configuration (for example, an invalid level or format string), or a
                sink or one of its keyword arguments is of an invalid type.
            SinkFileSystemError: If `logging_config.log_file` is a path that cannot be
                opened.
        """
        self.logging_config = logging_config

        # Find all server default sinks and remove them first.
        for label in [
            sink_label
            for sink_label, sink in self._sinks.items()
            if sink.is_server_default
        ]:
            self.remove_sink(label)

        # Set display colors per log level.
        logger.level("TRACE", color="<dim><magenta>")
        logger.level("DEBUG", color="<bold><cyan>")
        logger.level("INFO", color="<bold><blue>")
        logger.level("WARNING", color="<bold><yellow>")
        logger.level("ERROR", color="<bold><red>")
        logger.level("CRITICAL", color="<white><RED><bold>")
        logger.level("SUCCESS", color="<bold><green>")

        # Add default stdout logging
        self.add_sink(
            sink=sys.stdout,
            level=logging_config.level,
            format=self._log_formatter,
            label="stdout",
            colorize=color,
            is_server_default=True,
        )

        # Add default file based logging if specified
        if logging_config.log_file is not None:
            self.add_sink(
                sink=logging_config.log_file,
                level=logging_config.level,
                label="file",
                format=self._log_formatter,
                colorize=False,
                rotation=logging_config.rotation,
                retention=logging_config.retention,
                is_server_default=True,
            )

        # Emit after sinks are rebuilt so the audit warning reaches the log file too.
        if logging_config.log_secrets:
            self._logger.warning(
                "log_secrets is enabled: sensitive diagnostic values such as session "
                "ids will be written to the logs in the clear. Use for local "
                "debugging only."
            )
        if logging_config.log_traceback_variables:
            self._logger.warning(
                "log_traceback_variables is enabled: tracebacks will show the values of "
                "variables, which can include passwords. Use for local debugging only."
            )
