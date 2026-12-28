from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import SecretStr


@dataclass
class SinkInfo:
    """A sink that logs are written to.

    Attributes:
        handler_id: The ID that loguru gave the sink.
        sink: What the logs are written to.
        level: The lowest level the sink gets.
        label: The unique label of the sink.
        is_server_default: Whether the server added the sink itself.
        sink_kwargs: The arguments the sink was added to loguru with.
    """

    handler_id: int
    sink: Any
    level: str
    label: str
    is_server_default: bool
    # All kwargs passed to logger.add() (including format and level) so the sink can be
    # fully reconstructed when modify_sink tears it down and rebuilds it.
    sink_kwargs: dict = field(default_factory=dict)


class LoggingServiceProtocol(Protocol):
    """Manages the sinks that the server's logs are written to."""

    @abstractmethod
    def secret(self, value: str | SecretStr) -> str | SecretStr:
        """Gates a session secret for logging behind the `log_secrets` setting.

        Interpolate the result into a log message in place of the secret. When
        `log_secrets` is enabled the plain value is returned. When it is disabled, the
        default, the value is returned as a `pydantic.SecretStr`, which formats as
        `**********`.

        Only session diagnostics, such as session ids, go through this method. Account
        passwords and password hashes are never logged, even when `log_secrets` is
        enabled, so they must not be passed here.

        Args:
            value: The secret to gate, as a plain string or a `SecretStr`.

        Returns:
            The plain value when `log_secrets` is enabled, otherwise a `SecretStr`
            wrapping it.
        """

    @abstractmethod
    def add_sink(
        self,
        sink: Any,
        level: str,
        label: str,
        format: str | Callable[[Any], str] | None = None,
        is_server_default: bool = False,
        **kwargs,
    ) -> int:
        """Adds a new log sink to the logging service.

        All additional keyword arguments are forwarded directly to `loguru.logger.add`.

        Messages are escaped for every sink. Tracebacks are only escaped by the service's
        default formatter, which shows the values of variables when
        `log_traceback_variables` is enabled. A sink with a `format` of its own has the
        tracebacks of loguru, where `diagnose` decides on the values and follows the same
        setting unless it is given.

        Args:
            sink: The sink target, for example `sys.stdout`, a file path, or a
                callable.
            level: The minimum log level for this sink, for example `"DEBUG"` or
                `"INFO"`.
            label: A unique label for identifying and referencing this sink.
            format: A loguru format string or callable. When `None`, the service's
                default formatter is used.
            is_server_default: When `True`, marks this sink as a server-default sink.
                Defaults to `False`.
            **kwargs: Additional keyword arguments passed to `loguru.logger.add`.

        Returns:
            The handler ID returned by `loguru.logger.add`.

        Raises:
            SinkLabelAlreadyExistsError: If a sink with the given label is already
                registered.
            SinkConfigurationError: If `loguru.logger.add` rejects the sink
                configuration, for example an invalid level, filter, or format
                string, or `sink` or one of the forwarded keyword arguments is of an
                invalid type.
            SinkFileSystemError: If `sink` is a file path that cannot be opened, for
                example because the containing directory does not exist.
        """

    @abstractmethod
    def remove_sink(self, label: str) -> None:
        """Removes a registered log sink by its label.

        Args:
            label: The label of the sink to remove.

        Raises:
            SinkNotFoundError: If no sink with the given label is registered.
            StaleSinkHandlerError: If the sink's handler ID is no longer registered
                with loguru.
        """

    @abstractmethod
    def remove_all_sinks(self) -> None:
        """Removes all registered log sinks.

        Raises:
            StaleSinkHandlerError: If a sink's handler ID is no longer registered with
                loguru (raised via `remove_sink`).
        """

    @abstractmethod
    def modify_sink(self, label: str, sink: Any = ..., **overrides) -> None:
        """Modifies an existing log sink in-place by rebuilding it with updated
        parameters.

        Because loguru provides no update API, the existing sink is torn down and
        reconstructed with the merged configuration. Successive calls layer correctly
        because `SinkInfo.sink_kwargs` is kept up to date after each modification.

        The existing handler is removed via `loguru.logger.remove` before the
        replacement is added via `loguru.logger.add`. If rebuilding the replacement
        fails, the sink is re-added with its previous configuration so that logging
        through it continues uninterrupted, and the label keeps pointing at the
        (restored) handler's current ID, before the typed error describing the
        rebuild failure is raised. If that rollback itself fails, the sink is dropped
        from this service's bookkeeping (it is no longer registered with loguru
        either way) and the rollback failure is logged, while the original error is
        still raised to the caller so the reason the modification failed is never
        masked.

        Args:
            label: The label of the sink to modify.
            sink: A replacement sink target. When omitted, the existing sink target is
                preserved.
            **overrides: Additional loguru `logger.add` keyword arguments to update.
                Provided values are merged over the existing sink kwargs.

        Raises:
            SinkNotFoundError: If no sink with the given label is registered.
            StaleSinkHandlerError: If the existing handler's ID is no longer
                registered with loguru.
            SinkConfigurationError: If `loguru.logger.add` rejects the merged
                configuration when rebuilding the sink, for example an invalid level,
                filter, or format string, or the replacement sink or one of the
                merged keyword arguments is of an invalid type.
            SinkFileSystemError: If the replacement sink is a file path that cannot
                be opened.
        """

    @abstractmethod
    def get_all_sinks(self) -> list[SinkInfo]:
        """Returns all currently registered log sinks.

        Returns:
            A list of `SinkInfo` objects for all registered sinks, or an empty list if
            none have been added.
        """
