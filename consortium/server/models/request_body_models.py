from typing import Literal

from fastapi import UploadFile
from pydantic import UUID4, BaseModel, Field

from consortium.server.passwords import MAX_PASSWORD_LENGTH


# Moves to consortium.api.models.request_body_models once the password-hashing
# migration has landed (it is imported by user_accounts_api.py).
class CreateUserAccountRequestBodyModel(BaseModel):
    username: str
    password: str = Field(repr=False, max_length=MAX_PASSWORD_LENGTH)
    role_id: UUID4


# Multipart form body for uploading an asset. It stays in the server because it wraps
# FastAPI's `UploadFile`; clients send it as multipart form fields, not JSON.
class UploadAssetRequestBodyModel(BaseModel):
    file: UploadFile
    is_directory: bool
    name: str | None = None
    description: str | None = None
    directory_archive_file_format: (
        Literal[".zip", ".tar", ".tar.gz", ".tar.bz2", ".tar.xz"] | None
    ) = None
