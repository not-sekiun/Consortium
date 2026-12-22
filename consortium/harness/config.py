import re
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.policy import Mode, Risk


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


# One word, so it can be typed in a command, and never `user@host:port`, which names a
# server that is not in the configuration.
type ServerName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class ServerConfig(BaseModel):
    """A Consortium server the harness can log in to, as the REPL client does."""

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


type ArgumentValue = str | int | float | bool


class ArgumentMatch(BaseModel):
    """One test on one argument of a tool call. Set exactly one of the fields."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # `eq: null` matches an argument that is null; the other tests need a value.
    eq: ArgumentValue | None = None
    in_: list[ArgumentValue] | None = Field(default=None, alias="in", min_length=1)
    prefix: str | None = Field(default=None, min_length=1)
    regex: str | None = Field(default=None, min_length=1)
    # Path patterns, `**` included: matched with forward slashes.
    glob: str | list[str] | None = None

    @model_validator(mode="after")
    def exactly_one_test(self) -> Self:
        given = self.model_fields_set
        if len(given) != 1:
            raise ValueError(
                "Give exactly one of 'eq', 'in', 'prefix', 'regex' or 'glob'."
            )
        (field,) = given
        if field != "eq" and getattr(self, field) is None:
            name = "in" if field == "in_" else field
            raise ValueError(f"'{name}' needs a value.")
        if self.regex is not None:
            try:
                re.compile(self.regex)
            except re.error as exc:
                raise ValueError(f"Invalid regex {self.regex!r}: {exc}") from exc
        if isinstance(self.glob, list) and not self.glob:
            raise ValueError("'glob' needs at least one pattern.")
        globs = [self.glob] if isinstance(self.glob, str) else self.glob or []
        if not all(globs):
            raise ValueError("A 'glob' pattern cannot be empty.")
        return self


class PermissionRule(BaseModel):
    """Sets the risk of the calls to a tool, or of those whose arguments match."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # A tool name, or a pattern of names such as `mcp_*`.
    tool: str = Field(min_length=1)
    # Every argument named here must match. Without any, every call matches.
    when: dict[str, ArgumentMatch] = Field(default_factory=dict)
    risk: Risk = Field(strict=False)


class PermissionsConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # `--permission-mode` overrides it.
    mode: Mode = Field(default=Mode.ASK_RISKY, strict=False)
    # Checked in order, before the tools' own rules: the first that matches wins.
    rules: list[PermissionRule] = Field(default_factory=list)
    # The folder the permission audit log is written to, relative to the config file's
    # folder unless absolute; `null` turns the log off.
    audit_log: str | None = Field(default="logs", min_length=1)
    # A turn that asks for more is ended, so a model stuck in a loop stops.
    max_tool_calls_per_turn: int = Field(default=50, ge=1)


class WorkspaceConfig(BaseModel):
    """The folder the agent's file tools are kept to, and its shell commands start in.

    Without this section the agent has neither.
    """

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # Relative to the config file's folder unless absolute; created if missing.
    root: str = Field(min_length=1)
    # A shell command that runs for longer is stopped.
    command_timeout_seconds: int = Field(default=120, ge=1)


class HistoryConfig(BaseModel):
    """How long the conversation can grow before its older part is summarized."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # Once the conversation reaches about this many tokens, the model summarizes its
    # older part and the summary replaces it. `null` keeps every message.
    summarize_at_tokens: int | None = Field(default=24_000, ge=1_000)
    # How much of the most recent conversation is kept word for word, in tokens.
    keep_tokens: int = Field(default=6_000, ge=1)

    @model_validator(mode="after")
    def keep_less_than_the_limit(self) -> Self:
        if (
            self.summarize_at_tokens is not None
            and self.keep_tokens >= self.summarize_at_tokens
        ):
            raise ValueError("'keep_tokens' must be less than 'summarize_at_tokens'.")
        return self


class HarnessConfig(BaseModel):
    # Unknown keys are refused, so a misspelt `permissions:` is not silently dropped.
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    llm: LLMConfig
    # The first is connected to at startup.
    servers: dict[ServerName, ServerConfig] = Field(default_factory=dict)
    workspace: WorkspaceConfig | None = None
    permissions: PermissionsConfig = Field(default_factory=PermissionsConfig)
    history: HistoryConfig = Field(default_factory=HistoryConfig)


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
