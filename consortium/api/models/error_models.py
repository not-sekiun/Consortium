from pydantic import BaseModel, JsonValue


class ErrorModel(BaseModel):
    """Machine-readable error code, human-readable message and optional structured detail."""

    code: str
    message: str
    detail: dict[str, JsonValue] | None
