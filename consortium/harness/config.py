from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
)

from consortium.harness.exceptions import ModelConfigError


class LLMConfig(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    provider: Literal["openai", "anthropic", "ollama"]
    model: str = Field(min_length=1)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("provider", mode="before")
    @classmethod
    def normalize_provider(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("options")
    @classmethod
    def reject_model_overrides(cls, value: dict[str, Any]) -> dict[str, Any]:
        if value.keys() & {"model", "model_name"}:
            raise ValueError("Set the model in 'llm.model', not in 'llm.options'.")
        if "model_provider" in value:
            raise ValueError(
                "Set the provider in 'llm.provider', not in 'llm.options'."
            )
        return value


class ServerConfig(BaseModel):
    """The Consortium server the harness logs in to, as the REPL client does."""

    # Not `str_strip_whitespace`: that would strip the password too, and spaces at
    # either end of a password are part of it.
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    remote_host: str = Field(min_length=1)
    remote_port: int = Field(ge=1, le=65535)
    username: str = Field(min_length=1)
    password: SecretStr

    @field_validator("remote_host", "username", mode="before")
    @classmethod
    def strip_whitespace(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class HarnessConfig(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    llm: LLMConfig
    server: ServerConfig | None = None


def load_config(config_path: str | Path) -> HarnessConfig:
    """Read and validate the harness YAML configuration file."""
    path = Path(config_path)
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise ModelConfigError(f"Cannot read config file '{path}': {exc}") from exc
    except yaml.YAMLError as exc:
        raise ModelConfigError(f"Invalid YAML in config file '{path}'.") from exc

    try:
        return HarnessConfig.model_validate(config)
    except ValidationError as exc:
        raise ModelConfigError(f"Invalid model config '{path}': {exc}") from exc
