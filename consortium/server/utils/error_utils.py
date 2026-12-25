import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from consortium.framework._core.utils import _format_validation_error_location
from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)
from consortium.server.exceptions.object_exceptions.base_object_exception import (
    BaseObjectError,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)

if TYPE_CHECKING:
    from loguru import Logger


def format_validation_error(exc: ValidationError) -> str:
    # Pydantic's default `str(exc)` renders every error as a multi line block that
    # repeats the model name, appends the error type in brackets and tacks on a
    # documentation URL, which is noisy when all a caller wants to surface is what went
    # wrong and where. This collapses each error into a single readable line of the form
    # `<location>: <message> (type=<error type>)` and joins them, so callers can print
    # `format_validation_error(exc)` in place of a bare `exc`.
    #
    # The location is rendered with the same field path formatting the framework uses for
    # its own validation errors (`options[0].name` rather than the raw `('options', 0,
    # 'name')` tuple), so both surfaces read consistently. When an error has no location
    # (for example a model level validator failure) the location is reported as the
    # placeholder `(model)` rather than an empty string.
    #
    # An unknown field without a value can be part of a credential: YAML reads
    # `{token:secret}` and `{token: sec,ret}` as fields named `token:secret` and `ret`.
    # One whose name is not text can too, as in `{token: sec, 123}`. Only the section that
    # such a field is in is reported.
    errors = exc.errors()
    if not errors:
        return "No validation errors were reported."

    formatted_errors = []
    for error in errors:
        location, message = error["loc"], error["msg"]
        if error["type"] == "invalid_key" or (
            error["type"] == "extra_forbidden" and error["input"] is None
        ):
            location = location[:-1]
            message += (
                ". The name is not shown, because it can be part of a credential. Check "
                "for a missing space after a colon, or a value that needs quotes"
            )
        formatted_location = (
            _format_validation_error_location(location=location) or "(model)"
        )
        formatted_errors.append(
            f"{formatted_location}: {message} (type={error['type']})"
        )

    error_count = len(formatted_errors)
    header = f"{error_count} validation error{'s' if error_count != 1 else ''}:"
    return "\n".join([header, *(f"  - {line}" for line in formatted_errors)])


def is_domain_error(exc: BaseException) -> bool:
    # `EventsService.trigger_event` collects handler failures into an `ExceptionGroup`,
    # so the group itself is never a domain error even when every exception inside it is
    # one. Classifying by the contents keeps a group of expected event hook failures from
    # being reported as an overlooked exception. Groups can nest, so this recurses, and an
    # empty group is treated as unexpected since it carries nothing to classify.
    if isinstance(exc, BaseExceptionGroup):
        return bool(exc.exceptions) and all(
            is_domain_error(sub_exception) for sub_exception in exc.exceptions
        )
    return isinstance(exc, (BaseServiceError, BaseFrameworkError, BaseObjectError))


def log_and_propagate_error_on_service_method(func) -> Callable:
    def _log_service_method_error(
        logger: Logger, instance: Any, func_name: str, exc: Exception
    ) -> None:
        if is_domain_error(exc):
            logger.error(
                "Error in `{}.{}`. {}: {}",
                type(instance).__name__,
                func_name,
                type(exc).__name__,
                exc,
            )
        else:
            logger.opt(colors=True, exception=exc).critical(
                "<white><RED><bold>Unhandled exception in `{}.{}`. {}: {}</></></>",
                type(instance).__name__,
                func_name,
                type(exc).__name__,
                exc,
            )

    @functools.wraps(func)
    async def async_wrapper(self, *args, **kwargs):
        try:
            return await func(self, *args, **kwargs)
        except Exception as exc:
            _log_service_method_error(self._logger, self, func.__name__, exc)
            raise

    @functools.wraps(func)
    def sync_wrapper(self, *args, **kwargs):
        try:
            return func(self, *args, **kwargs)
        except Exception as exc:
            _log_service_method_error(self._logger, self, func.__name__, exc)
            raise

    if inspect.iscoroutinefunction(func):
        return async_wrapper
    else:
        return sync_wrapper
