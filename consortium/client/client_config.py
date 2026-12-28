import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO

import yaml
from pydantic import BaseModel, ValidationError

from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.alias_models import Alias, AliasesConfig, AliasFile
from consortium.client.models.client_models import ClientConfig, Release, ServerConfig
from consortium.client.ui.formatters import format_validation_error

# File directory path related config variables. This is necessary since it allows the
# client to be portable and not rely on hardcoded file paths even if they are relative
CONSORTIUM_ROOT = Path(__file__).resolve().parents[2]
RELEASE_JSON_FILE = CONSORTIUM_ROOT / "data" / "release.json"
# Edited by the user, and never written by the client.
CLIENT_CONFIG_YAML_FILE = CONSORTIUM_ROOT / "data" / "client" / "client_config.yaml"
# The aliases set at the prompt, written by the client. Missing until there is one.
ALIASES_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "aliases.json"

_cached_client_release: tuple[Path, Release] | None = None


# The default paths are read from the module constants above inside each function body,
# not bound as default argument values, so monkeypatching a constant takes effect.
def _read_file(
    path: str | Path, description: str, parse: Callable[[TextIO], Any]
) -> Any:
    try:
        with open(path, encoding="utf-8") as file:
            return parse(file)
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
    # PyYAML raises a plain ValueError for an impossible date, such as 2026-13-01. Its
    # messages can quote the file, which holds a password, so only the place is reported.
    except (yaml.YAMLError, ValueError) as exc:
        mark = getattr(exc, "problem_mark", None)
        place = "" if mark is None else f" (line {mark.line + 1})"
        raise ConfigLoadError(
            f"The {description} file '{path}' is not valid YAML{place}."
        ) from None


def _validate[T: BaseModel](
    data: Any, model: type[T], path: str | Path, description: str
) -> T:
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
    # overrides (the client command's flags) maps the path of a setting, such as
    # `logging.level`, to the value that replaces the one in the file.
    path = CLIENT_CONFIG_YAML_FILE if path is None else path
    description = "client configuration"
    data = _read_file(path=path, description=description, parse=yaml.safe_load)
    config = _validate(
        data=data, model=ClientConfig, path=path, description=description
    )
    if overrides:
        # Applied after the file is validated, so an error here is about an override.
        for setting, value in overrides.items():
            *sections, field = setting.split(".")
            section = data
            for name in sections:
                section = section.setdefault(name, {})
            section[field] = value
        try:
            config = ClientConfig.model_validate(data)
        except ValidationError as exc:
            raise ConfigLoadError(
                f"Invalid client option:\n{format_validation_error(exc)}"
            ) from exc

    for server in config.servers.values():
        if server.tls_ca_file is not None:
            server.tls_ca_file = str(CONSORTIUM_ROOT / server.tls_ca_file)
    if config.logging.log_file is not None:
        config.logging.log_file = str(CONSORTIUM_ROOT / config.logging.log_file)
    return config


# The server with that name, or the first one without a name. None if there are no servers.
def pick_server(
    servers: Mapping[str, ServerConfig], name: str | None
) -> tuple[str, ServerConfig] | None:
    if name is None:
        return next(iter(servers.items()), None)
    if name not in servers:
        raise ConfigLoadError(
            f"No server is named '{name}'. Known servers: {', '.join(servers) or 'none'}."
        )
    return name, servers[name]


# The name and details of the server to log in to at startup. `details` (the client
# command's flags) replace those in the file, and the result then has no name, as it is
# not the server that the name stands for.
def select_startup_server(
    servers: Mapping[str, ServerConfig], name: str | None, details: dict[str, Any]
) -> tuple[str, ServerConfig] | None:
    picked = pick_server(servers=servers, name=name)
    if not details:
        return picked
    base = {} if picked is None else picked[1].model_dump()
    try:
        return "", ServerConfig.model_validate(base | details)
    except ValidationError as exc:
        raise ConfigLoadError(
            f"Invalid client option:\n{format_validation_error(exc)}"
        ) from exc


# An alias that is in both groups is global.
def _build_aliases(
    local: dict[str, str], global_: dict[str, str], source: Path
) -> dict[str, Alias]:
    return {
        name: Alias(command=command, is_global=False, source=source)
        for name, command in local.items()
    } | {
        name: Alias(command=command, is_global=True, source=source)
        for name, command in global_.items()
    }


def aliases_from_config(config: AliasesConfig, source: Path) -> dict[str, Alias]:
    return _build_aliases(local=config.local, global_=config.global_, source=source)


def load_aliases(path: str | Path) -> dict[str, Alias]:
    description = "alias configuration"
    data = _read_file(path=path, description=description, parse=json.load)
    file = _validate(data=data, model=AliasFile, path=path, description=description)
    return _build_aliases(
        local=file.local_aliases, global_=file.global_aliases, source=Path(path)
    )


def load_saved_aliases() -> dict[str, Alias]:
    return load_aliases(path=ALIASES_JSON_FILE) if ALIASES_JSON_FILE.exists() else {}


def save_aliases(aliases: dict[str, Alias]) -> None:
    file = AliasFile(local_aliases={}, global_aliases={})
    for name, alias in aliases.items():
        group = file.global_aliases if alias.is_global else file.local_aliases
        group[name] = alias.command
    ALIASES_JSON_FILE.write_text(file.model_dump_json(indent=4), encoding="utf-8")


def get_client_release() -> Release:
    # Cached per path, so tests that point RELEASE_JSON_FILE elsewhere get a fresh load.
    global _cached_client_release
    if (
        _cached_client_release is not None
        and _cached_client_release[0] == RELEASE_JSON_FILE
    ):
        return _cached_client_release[1]

    description = "client release metadata"
    data = _read_file(path=RELEASE_JSON_FILE, description=description, parse=json.load)
    release = _validate(
        data=data, model=Release, path=RELEASE_JSON_FILE, description=description
    )
    _cached_client_release = (RELEASE_JSON_FILE, release)
    return release
