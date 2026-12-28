"""The settings in the config models, the shipped config files and the command line
options are kept in step: a setting added to one has to be added to the others."""

import argparse
import pathlib
from typing import Any, get_args

import pytest
import yaml
from pydantic import BaseModel

from consortium.cli.commands import (
    client as client_command,
    harness as harness_command,
    server as server_command,
)
from consortium.client.models.client_models import ClientConfig
from consortium.harness.config import HarnessConfig
from consortium.server.models.server_models import ServerConfigFileModel

DATA_DIRECTORY = pathlib.Path(__file__).parents[2] / "data"


# Settings that can only be set in the file: collections of named entries, and the time
# limits of extensions, which nobody changes for a single run.
FILE_ONLY = {
    "aliases.local",
    "aliases.global",
    "llm.options",
    "servers",
    "permissions.rules",
    "server.extensions.timeouts",
}


# The path of every setting in a config model, such as `server.ssl.keyfile`.
def _model_settings(model: type[BaseModel], prefix: str = "") -> set[str]:
    settings = set()
    for name, field in model.model_fields.items():
        setting = prefix + (field.alias or name)
        # An optional section, such as the harness's workspace, is a union with None.
        annotation, *_ = get_args(field.annotation) or [field.annotation]
        if (
            setting not in FILE_ONLY
            and isinstance(annotation, type)
            and issubclass(annotation, BaseModel)
        ):
            settings |= _model_settings(model=annotation, prefix=f"{setting}.")
        else:
            settings.add(setting)
    return settings


def _file_settings(section: dict[str, Any], prefix: str = "") -> set[str]:
    settings = set()
    for name, value in section.items():
        if isinstance(value, dict) and prefix + name not in FILE_ONLY:
            settings |= _file_settings(section=value, prefix=f"{prefix}{name}.")
        else:
            settings.add(prefix + name)
    return settings


def _option_settings(command: Any) -> set[str]:
    subparsers = argparse.ArgumentParser().add_subparsers()
    command.register_parser(subparsers=subparsers)
    (parser,) = subparsers.choices.values()
    return {action.dest for action in parser._actions if "." in action.dest}


@pytest.mark.parametrize(
    ("model", "command", "file"),
    [
        (ServerConfigFileModel, server_command, "server/server_config.yaml"),
        (ClientConfig, client_command, "client/client_config.yaml"),
        (HarnessConfig, harness_command, "harness/harness_config.yaml"),
    ],
    ids=["server", "client", "harness"],
)
def test_every_setting_is_in_the_shipped_file_and_has_an_option(model, command, file):
    content = yaml.safe_load((DATA_DIRECTORY / file).read_text(encoding="utf-8"))
    settings = _model_settings(model=model)

    model.model_validate(content)
    assert _file_settings(section=content) == settings
    assert _option_settings(command=command) == settings - FILE_ONLY
