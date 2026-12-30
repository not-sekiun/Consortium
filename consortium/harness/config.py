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

from consortium.api.models.enums import OpSecLevel
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.policy import Mode, Risk, opsec_rank
from consortium.terminal.support import ColorSetting, SymbolsSetting

CONSORTIUM_ROOT = Path(__file__).resolve().parents[2]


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
    # Replaces the built-in prompt, which tells the model how Consortium works.
    system_prompt: str | None = Field(default=None, min_length=1)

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
    use_tls: bool = False
    # The certificates to trust in place of the system's.
    tls_ca_file: str | None = Field(default=None, min_length=1)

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


_MITRE_TECHNIQUE_ID_RE = re.compile(
    r"^T[0-9]{4}(?:\.[0-9]{3})?$", re.ASCII | re.IGNORECASE
)
_MITRE_TACTIC_RE = re.compile(r"^[a-z][a-z0-9-]*$", re.ASCII | re.IGNORECASE)


def _parse_opsec_level(value: Any) -> Any:
    if value is None or isinstance(value, OpSecLevel):
        return value
    if isinstance(value, str):
        return OpSecLevel(value.strip().upper())
    return value


class OpSecFilter(BaseModel):
    """Filter agent tasking calls by the target capability's OPSEC safety level."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    level: OpSecLevel | None = None
    in_: list[OpSecLevel] | None = Field(default=None, alias="in", min_length=1)
    min_level: OpSecLevel | None = None
    max_level: OpSecLevel | None = None
    untagged: bool | None = None

    @field_validator("level", "min_level", "max_level", mode="before")
    @classmethod
    def normalize_level(cls, value: Any) -> Any:
        return _parse_opsec_level(value)

    @field_validator("in_", mode="before")
    @classmethod
    def normalize_level_list(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [_parse_opsec_level(item) for item in value]
        return value

    @model_validator(mode="after")
    def validate_combinations(self) -> Self:
        given = self.model_fields_set
        if not given:
            raise ValueError(
                "Give at least one of 'level', 'in', 'min_level', 'max_level' or "
                "'untagged'."
            )
        for field_name in given:
            if getattr(self, field_name) is None:
                display = "in" if field_name == "in_" else field_name
                raise ValueError(f"'{display}' needs a value.")
        has_level_tests = bool(given & {"level", "in_", "min_level", "max_level"})
        if self.untagged is True and has_level_tests:
            raise ValueError(
                "'untagged: true' cannot be combined with 'level', 'in', "
                "'min_level' or 'max_level'."
            )
        if self.level is not None and (given - {"level", "untagged"}):
            raise ValueError(
                "'level' cannot be combined with 'in', 'min_level' or 'max_level'."
            )
        if self.in_ is not None and (
            self.min_level is not None or self.max_level is not None
        ):
            raise ValueError("'in' cannot be combined with 'min_level' or 'max_level'.")
        if (
            self.min_level is not None
            and self.max_level is not None
            and opsec_rank(self.min_level) > opsec_rank(self.max_level)
        ):
            raise ValueError(
                f"'min_level' ({self.min_level.value}) cannot be higher than "
                f"'max_level' ({self.max_level.value})."
            )
        return self


class MitreFilter(BaseModel):
    """Filter agent tasking calls by the target capability's MITRE ATT&CK tags."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # Technique IDs such as `T1059` (matches T1059 and all T1059.*) or `T1059.001`.
    techniques: list[str] | None = Field(default=None, min_length=1)
    # Tactic slugs such as `discovery`, `execution`, `credential-access`, `impact`.
    tactics: list[str] | None = Field(default=None, min_length=1)
    untagged: bool | None = None

    @field_validator("techniques")
    @classmethod
    def validate_techniques(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized: list[str] = []
        for item in value:
            cleaned = item.strip().upper()
            if not _MITRE_TECHNIQUE_ID_RE.fullmatch(cleaned):
                raise ValueError(
                    f"Invalid MITRE ATT&CK technique id {item!r}. "
                    "Expected format 'T1234' or 'T1234.001'."
                )
            normalized.append(cleaned)
        return normalized

    @field_validator("tactics")
    @classmethod
    def validate_tactics(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized: list[str] = []
        for item in value:
            cleaned = item.strip().lower()
            if not _MITRE_TACTIC_RE.fullmatch(cleaned):
                raise ValueError(
                    f"Invalid MITRE ATT&CK tactic {item!r}. "
                    "Expected a non-empty slug such as 'discovery' or "
                    "'credential-access'."
                )
            normalized.append(cleaned)
        return normalized

    @model_validator(mode="after")
    def validate_combinations(self) -> Self:
        given = self.model_fields_set
        if not given:
            raise ValueError(
                "Give at least one of 'techniques', 'tactics' or 'untagged'."
            )
        for field_name in given:
            if getattr(self, field_name) is None:
                raise ValueError(f"'{field_name}' needs a value.")
        if self.untagged is True and (
            self.techniques is not None or self.tactics is not None
        ):
            raise ValueError(
                "'untagged: true' cannot be combined with 'techniques' or 'tactics'."
            )
        return self


class PermissionRule(BaseModel):
    """Sets the risk of the calls to a tool, or of those whose arguments match."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # A tool name, or a pattern of names such as `mcp_*`.
    tool: str = Field(min_length=1)
    # Every argument named here must match. Without any, every call matches.
    when: dict[str, ArgumentMatch] = Field(default_factory=dict)
    # Optional OPSEC safety and MITRE ATT&CK filters for agent tasking (`task_agent`).
    opsec: OpSecFilter | None = None
    mitre: MitreFilter | None = None
    risk: Risk = Field(strict=False)

    @model_validator(mode="after")
    def reject_null_filters(self) -> Self:
        for field_name in ("opsec", "mitre"):
            if (
                field_name in self.model_fields_set
                and getattr(self, field_name) is None
            ):
                raise ValueError(
                    f"'{field_name}' cannot be null; omit it or provide filter fields."
                )
        return self


class PermissionsConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    mode: Mode = Field(default=Mode.ASK_RISKY, strict=False)
    # Checked in order, before the tools' own rules: the first that matches wins.
    rules: list[PermissionRule] = Field(default_factory=list)
    # The folder the permission audit log is written to; `null` turns the log off.
    audit_log: str | None = Field(default="data/harness/logs", min_length=1)
    # A model that has used them up has to answer without tools, and a turn that asks for
    # more is ended, so a model stuck in a loop stops.
    max_tool_calls_per_turn: int = Field(default=50, ge=1)


class WorkspaceConfig(BaseModel):
    """The folder the agent's file tools are kept to, and its shell commands start in.

    Without this section the agent has neither.
    """

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    # Created if missing.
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


class TerminalConfig(BaseModel):
    """How the interactive UI is drawn."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    color: ColorSetting = "auto"
    symbols: SymbolsSetting = "auto"


class LoggingConfig(BaseModel):
    """The harness's own log, apart from the permission audit log."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    level: Literal[
        "TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"
    ] = "INFO"
    # `null` turns the log off: it is never written to the terminal.
    log_file: str | None = Field(default=None, min_length=1)
    rotation: str | int | None = None
    retention: str | int | None = 1


class HarnessConfig(BaseModel):
    # Unknown keys are refused, so a misspelt `permissions:` is not silently dropped.
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    llm: LLMConfig
    # The first is connected to at startup, unless --server names another.
    servers: dict[ServerName, ServerConfig] = Field(default_factory=dict)
    workspace: WorkspaceConfig | None = None
    permissions: PermissionsConfig = Field(default_factory=PermissionsConfig)
    history: HistoryConfig = Field(default_factory=HistoryConfig)
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)


def load_config(
    config_path: str | Path, overrides: dict[str, Any] | None = None
) -> HarnessConfig:
    """Read and validate the harness YAML configuration file.

    `overrides` maps the path of a setting, such as `llm.model`, to the value that
    replaces the one in the file. Relative paths in the result are resolved from the
    Consortium project root.
    """
    path = Path(config_path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise ModelConfigError(f"Cannot read config file '{path}': {exc}") from exc
    # PyYAML raises a plain ValueError for an impossible date, such as 2026-13-01.
    except (yaml.YAMLError, ValueError) as exc:
        raise ModelConfigError(f"Invalid YAML in config file '{path}'.") from exc

    try:
        config = HarnessConfig.model_validate(data)
    except ValidationError as exc:
        raise ModelConfigError(f"Invalid model config '{path}': {exc}") from exc
    if overrides:
        # Applied after the file is validated, so an error here is about an override.
        for setting, value in overrides.items():
            *sections, field = setting.split(".")
            section = data
            for name in sections:
                section[name] = section.get(name) or {}
                section = section[name]
            section[field] = value
        try:
            config = HarnessConfig.model_validate(data)
        except ValidationError as exc:
            raise ModelConfigError(f"Invalid harness option: {exc}") from exc

    for server in config.servers.values():
        if server.tls_ca_file is not None:
            server.tls_ca_file = str(CONSORTIUM_ROOT / server.tls_ca_file)
    if config.workspace is not None:
        config.workspace.root = str(CONSORTIUM_ROOT / config.workspace.root)
    if config.permissions.audit_log is not None:
        config.permissions.audit_log = str(
            CONSORTIUM_ROOT / config.permissions.audit_log
        )
    if config.logging.log_file is not None:
        config.logging.log_file = str(CONSORTIUM_ROOT / config.logging.log_file)
    return config
