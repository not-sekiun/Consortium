from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator
from pydantic.types import PathType


def _resolve_project_path(path: Path) -> Path:
    return Path(__file__).parents[3] / path


type ProjectPath = Annotated[Path, AfterValidator(_resolve_project_path)]
type ProjectFilePath = Annotated[ProjectPath, PathType("file")]
