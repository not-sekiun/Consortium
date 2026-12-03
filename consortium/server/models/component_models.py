from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from consortium.framework._core.components.component_status import State
from consortium.server.models.error_models import ErrorModel

ComponentType = Literal["plugin", "event-hook", "listener", "agent"]


class ComponentManifestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    entry_point: str
    enabled: bool
    type: ComponentType | None = None

    @field_validator("entry_point")
    @classmethod
    def _validate_entry_point(cls, value: str) -> str:
        if ":" not in value:
            raise ValueError(
                "The 'entry_point' field must be in the format 'module_path:SymbolName'"
            )
        component_module, component_symbol = value.split(":", 1)
        # The module path becomes a filesystem path under the component directory, so
        # every dotted part and the symbol must be plain Python identifiers.
        module_parts = component_module.split(".")
        if not all(part.isidentifier() for part in module_parts) or (
            not component_symbol.isidentifier()
        ):
            raise ValueError(
                "The 'entry_point' module path and symbol must be valid Python "
                "identifiers in the format 'module_path:SymbolName'"
            )
        return value

    @field_validator("type", mode="before")
    @classmethod
    def _reject_null_type(cls, value: Any) -> Any:
        # `type` may be omitted in legacy manifests, but an explicit JSON `null` is invalid.
        if value is None:
            raise ValueError("The 'type' field cannot be null")
        return value


class StatusModel(BaseModel):
    state: State
    error: ErrorModel | None
