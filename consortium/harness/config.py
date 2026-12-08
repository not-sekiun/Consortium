from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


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


class HarnessConfig(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    llm: LLMConfig
