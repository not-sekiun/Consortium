import os
import pathlib
from typing import Any

from pydantic import BaseModel, ValidationError

from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    BaseConfigLoadError,
    LoggingConfigLoadError,
    ServerConfigLoadError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.utils.error_utils import format_validation_error

# Config loading is split in two layers so every config file is read the same way:
# - `_load_json_config` is the only place that reads a file, validates it and turns
#   failures into a typed error. Fix a read or validation edge case here once.
# - The public `load_*_config` functions hold only what is special about one config
#   (environment overrides, the debug flag, whether a missing file is allowed).
# The loaders take a path and never work out default paths themselves: callers get those
# from `consortium.server.services.paths_service`, which holds every server path. The
# client follows the same pattern in `consortium/client/client_config.py`.


def _load_json_config[T: BaseModel](
    path: pathlib.Path,
    model: type[T],
    error_type: type[BaseConfigLoadError],
    description: str,
    *,
    missing_ok: bool = False,
) -> T:
    # With missing_ok, a file that does not exist yields the model's defaults; a file
    # that exists but cannot be read or validated is always an error.
    detail = {"path": str(path)}
    try:
        with open(path, encoding="utf-8") as file:
            raw_text = file.read()
    except FileNotFoundError:
        if missing_ok:
            return model()
        raise error_type(
            message=f"{description.capitalize()} file '{path}' does not exist.",
            detail=detail,
        ) from None
    except PermissionError:
        raise error_type(
            message=f"Permission denied when attempting to read {description} file '{path}'.",
            detail=detail,
        ) from None
    except UnicodeDecodeError:
        raise error_type(
            message=f"{description.capitalize()} file '{path}' does not contain valid UTF-8 text.",
            detail=detail,
        ) from None
    except OSError as exc:
        raise error_type(
            message=f"Could not read {description} file '{path}': {exc}",
            detail=detail,
        ) from None

    try:
        return model.model_validate_json(raw_text)
    except ValidationError as exc:
        raise error_type(
            message=f"{description.capitalize()} file '{path}' is invalid:\n{format_validation_error(exc=exc)}",
            detail=detail,
        ) from None


def load_server_config(
    path: pathlib.Path | str,
    *,
    missing_ok: bool = False,
    overrides: dict[str, Any] | None = None,
) -> ServerConfigModel:
    # Raises ServerConfigLoadError. missing_ok lets a missing file fall back to model
    # defaults; callers pass it only for the default path, never for one the user named.
    # overrides (the server command's flags) take precedence over the environment, which
    # takes precedence over the file.
    config = _load_json_config(
        pathlib.Path(path),
        ServerConfigModel,
        ServerConfigLoadError,
        "server configuration",
        missing_ok=missing_ok,
    )
    # Container deployments can select a database without editing the config file.
    if database_url := os.environ.get("CONSORTIUM_DATABASE_URL"):
        config = config.model_copy(update={"database": database_url})
    if overrides:
        try:
            config = ServerConfigModel.model_validate(
                {**config.model_dump(), **overrides}
            )
        except ValidationError as exc:
            raise ServerConfigLoadError(
                message=f"Invalid server option:\n{format_validation_error(exc=exc)}",
                detail={"overrides": sorted(overrides)},
            ) from None
    return config


def load_logging_config(
    path: pathlib.Path | str, *, debug: bool = False
) -> LoggingConfigModel:
    # Raises LoggingConfigLoadError. debug forces level DEBUG, after validation, so an
    # invalid configured level is still reported.
    config = _load_json_config(
        pathlib.Path(path),
        LoggingConfigModel,
        LoggingConfigLoadError,
        "logging configuration",
    )
    if debug:
        config = config.model_copy(update={"level": "DEBUG"})
    return config
