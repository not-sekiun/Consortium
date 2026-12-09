from typing import Any, Literal

from fastapi import UploadFile
from pydantic import UUID4, BaseModel, Field, JsonValue

from consortium.api.models.enums import UserPermissions
from consortium.server.passwords import MAX_PASSWORD_LENGTH


class AgentTaskRequestBodyModel(BaseModel):
    command: str
    arguments: dict[str, Any] | list[Any]


class CreateUserAccountRequestBodyModel(BaseModel):
    username: str
    password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)
    role_id: UUID4


class CreateRoleRequestBodyModel(BaseModel):
    name: str
    description: str = ""
    permissions: list[UserPermissions]


# Request bodies for the POST endpoints that create a listener or an agent generator
# from a template. A created object's `name` and `description` are display metadata and
# are therefore separate fields from `options`, which carries the creating template's
# configuration option values. Templates remain free to declare their own option named
# `name` or `description`: those live inside `options` and never collide with the
# display metadata fields here.
class CreateListenerRequestBodyModel(BaseModel):
    options: dict[str, Any]
    name: str | None = None
    description: str = ""


class CreateAgentGeneratorRequestBodyModel(BaseModel):
    options: dict[str, Any]
    name: str | None = None
    description: str = ""


class UpdateAgentRequestBodyModel(BaseModel):
    name: str | None = None
    description: str | None = None


class UpdateAgentGeneratorRequestBodyModel(BaseModel):
    name: str | None = None
    description: str | None = None
    parameters: dict[str, Any] | None = None


class UpdateListenerRequestBodyModel(BaseModel):
    name: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] | None = None


class UpdateDisplayNameRequestBodyModel(BaseModel):
    display_name: str


# Shared request body for the PATCH endpoints of the repository-backed APIs
# (/api/assets, /api/artifacts, /api/payloads). Only `name` and `description` are
# exposed over the REST API; a resource's `data` (its metadata contract) is never
# updatable over the endpoint and is intentionally omitted here.
class UpdateRepositoryResourceRequestBodyModel(BaseModel):
    name: str | None = None
    description: str | None = None


class UploadAssetRequestBodyModel(BaseModel):
    file: UploadFile
    is_directory: bool
    name: str | None = None
    description: str | None = None
    directory_archive_file_format: (
        Literal[".zip", ".tar", ".tar.gz", ".tar.bz2", ".tar.xz"] | None
    ) = None
