import os
import pathlib
from typing import Any

import yaml
from pydantic import ValidationError

from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    ServerConfigLoadError,
)
from consortium.server.models.server_models import ServerConfigFileModel
from consortium.server.utils.error_utils import format_validation_error

# The client and the harness read their own YAML files the same way, in
# `consortium/client/client_config.py` and `consortium/harness/config.py`.


def load_server_config(
    path: pathlib.Path | str,
    *,
    missing_ok: bool = False,
    overrides: dict[str, Any] | None = None,
) -> ServerConfigFileModel:
    # Raises ServerConfigLoadError. missing_ok lets a missing file fall back to model
    # defaults; callers pass it only for the default path, never for one the user named.
    # The path is always given: callers get the default one from
    # `consortium.server.services.paths_service`, which holds every server path.
    # overrides maps the path of a setting, such as `server.ssl.keyfile`, to its value.
    # They (the server command's flags) take precedence over the environment, which
    # takes precedence over the file.
    path = pathlib.Path(path)
    data = _read_yaml_file(path=path, missing_ok=missing_ok)
    try:
        config = ServerConfigFileModel.model_validate(data)
    except ValidationError as exc:
        raise ServerConfigLoadError(
            message=f"Server configuration file '{path}' is invalid:\n{format_validation_error(exc=exc)}",
            detail={"path": str(path)},
        ) from None

    overrides = dict(overrides or {})
    # Container deployments can select a database without editing the config file.
    if database_url := os.environ.get("CONSORTIUM_DATABASE_URL"):
        overrides = {"server.database.url": database_url} | overrides
    if not overrides:
        return config

    # Applied after the file is validated, so an error here is about an override.
    for setting, value in overrides.items():
        *sections, field = setting.split(".")
        section = data
        for name in sections:
            section = section.setdefault(name, {})
        section[field] = value
    try:
        return ServerConfigFileModel.model_validate(data)
    except ValidationError as exc:
        raise ServerConfigLoadError(
            message=f"Invalid server option:\n{format_validation_error(exc=exc)}",
            detail={"overrides": sorted(overrides)},
        ) from None


def _read_yaml_file(path: pathlib.Path, missing_ok: bool) -> Any:
    detail = {"path": str(path)}
    try:
        with open(path, encoding="utf-8") as file:
            return yaml.safe_load(file)
    except FileNotFoundError:
        if missing_ok:
            return {}
        raise ServerConfigLoadError(
            message=f"Server configuration file '{path}' does not exist.",
            detail=detail,
        ) from None
    except PermissionError:
        raise ServerConfigLoadError(
            message=f"Permission denied when attempting to read server configuration file '{path}'.",
            detail=detail,
        ) from None
    except UnicodeDecodeError:
        raise ServerConfigLoadError(
            message=f"Server configuration file '{path}' does not contain valid UTF-8 text.",
            detail=detail,
        ) from None
    except OSError as exc:
        raise ServerConfigLoadError(
            message=f"Could not read server configuration file '{path}': {exc}",
            detail=detail,
        ) from None
    # PyYAML raises a plain ValueError for an impossible date, such as 2026-13-01. Its
    # messages can quote the file, which holds passwords, so only the place is reported.
    except (yaml.YAMLError, ValueError) as exc:
        mark = getattr(exc, "problem_mark", None)
        place = "" if mark is None else f" (line {mark.line + 1})"
        raise ServerConfigLoadError(
            message=f"Server configuration file '{path}' is not valid YAML{place}.",
            detail=detail,
        ) from None
