import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.alias_models import Alias, AliasesConfig
from consortium.client.models.client_models import ClientConfig, Release
from consortium.client.models.logging_models import LoggingConfigModel
from consortium.client.utils.formatter_utils import format_validation_error

# File directory path related config variables. This is necessary since it allows the
# client to be portable and not rely on hardcoded file paths even if they are relative
CONSORTIUM_ROOT = Path(__file__).resolve().parents[2]
RELEASE_JSON_FILE = CONSORTIUM_ROOT / "data" / "release.json"
CLIENT_CONFIG_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "client_config.json"
ALIASES_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "aliases.json"
LOGGING_CONFIG_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "logging_config.json"

_cached_client_release: tuple[Path, Release] | None = None


# The default paths are read from the module constants above inside each function body,
# not bound as default argument values, so monkeypatching a constant takes effect.
def _load_json_config[T: BaseModel](
    path: str | Path,
    model: type[T],
    description: str,
) -> T:
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError as exc:
        raise ConfigLoadError(
            f"Could not find the {description} file at '{path}'."
        ) from exc
    except IsADirectoryError as exc:
        raise ConfigLoadError(
            f"The {description} path '{path}' is a directory, not a file."
        ) from exc
    except PermissionError as exc:
        raise ConfigLoadError(
            f"Permission denied when attempting to read the {description} file at '{path}'."
        ) from exc
    except UnicodeDecodeError as exc:
        raise ConfigLoadError(
            f"The {description} file '{path}' does not contain valid UTF-8 text."
        ) from exc
    except json.JSONDecodeError as exc:
        raise ConfigLoadError(
            f"The {description} file '{path}' does not contain valid JSON data."
        ) from exc
    except OSError as exc:
        raise ConfigLoadError(
            f"Could not read the {description} file at '{path}': {exc}"
        ) from exc

    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigLoadError(
            f"The {description} file '{path}' does not adhere to the expected "
            f"{description} format:\n{format_validation_error(exc)}"
        ) from exc


def load_client_config(
    path: str | Path | None = None, overrides: dict[str, Any] | None = None
) -> ClientConfig:
    # overrides (the client command's flags) replace the matching fields of the file.
    config = _load_json_config(
        path or CLIENT_CONFIG_JSON_FILE, ClientConfig, "client configuration"
    )
    # Relative to the project root in the file, but to the working directory in a flag.
    if config.tls_ca_file is not None:
        config.tls_ca_file = str(CONSORTIUM_ROOT / config.tls_ca_file)
    if not overrides:
        return config
    try:
        return ClientConfig.model_validate(config.model_dump() | overrides)
    except ValidationError as exc:
        raise ConfigLoadError(
            f"Invalid client option:\n{format_validation_error(exc)}"
        ) from exc


def load_client_logging_config(
    path: str | Path | None = None, *, debug: bool = False
) -> LoggingConfigModel:
    # debug forces level DEBUG, after validation, so an invalid configured level is
    # still reported.
    config = _load_json_config(
        path or LOGGING_CONFIG_JSON_FILE, LoggingConfigModel, "logging configuration"
    )
    if debug:
        config = config.model_copy(update={"level": "DEBUG"})
    return config


def load_aliases(path: str | Path | None = None) -> dict[str, Alias]:
    config = _load_json_config(
        path or ALIASES_JSON_FILE, AliasesConfig, "alias configuration"
    )
    aliases = {
        name: Alias(command=command, is_global=False)
        for name, command in config.local_aliases.items()
    }
    aliases.update(
        (name, Alias(command=command, is_global=True))
        for name, command in config.global_aliases.items()
    )
    return aliases


def get_client_release() -> Release:
    # Cached per path, so tests that point RELEASE_JSON_FILE elsewhere get a fresh load.
    global _cached_client_release
    if (
        _cached_client_release is not None
        and _cached_client_release[0] == RELEASE_JSON_FILE
    ):
        return _cached_client_release[1]

    release = _load_json_config(RELEASE_JSON_FILE, Release, "client release metadata")
    _cached_client_release = (RELEASE_JSON_FILE, release)
    return release
