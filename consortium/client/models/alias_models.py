from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


# The `aliases` section of the client configuration.
class AliasesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    local: dict[str, str] = Field(default_factory=dict)
    global_: dict[str, str] = Field(default_factory=dict, alias="global")


# The whole of an alias file.
class AliasFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    local_aliases: dict[str, str]
    global_aliases: dict[str, str]


@dataclass
class Alias:
    command: str
    is_global: bool
    # The file it is defined in.
    source: Path
