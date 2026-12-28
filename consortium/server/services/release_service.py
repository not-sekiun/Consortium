import json
import pathlib
from functools import cached_property

from pydantic import ValidationError

from consortium.framework.objects.release_objects import ReleaseFileModel
from consortium.framework.service_exceptions.release_service_exceptions import (
    ReleaseFileEncodingError,
    ReleaseFileJSONError,
    ReleaseFileSchemaError,
    ReleaseFileSystemError,
)
from consortium.framework.services.release_service import (
    ReleaseServiceProtocol,
)
from consortium.server.utils.error_utils import format_validation_error
from consortium.server.utils.filesystem_utils import wrap_filesystem_errors


class ReleaseService(ReleaseServiceProtocol):
    def __init__(self, release_json_file: pathlib.Path):
        self._release_json_file = release_json_file

    def __str__(self):
        return "Release Service"

    def __repr__(self):
        return "ReleaseService()"

    @cached_property
    def release(self) -> ReleaseFileModel:
        with wrap_filesystem_errors(
            ReleaseFileSystemError,
            operation="read the release JSON file",
            path=self._release_json_file,
        ):
            raw_bytes = self._release_json_file.read_bytes()

        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReleaseFileEncodingError(
                path=str(self._release_json_file),
                underlying_error=f"{type(exc).__name__}: {exc}",
            ) from exc

        try:
            parsed_json = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ReleaseFileJSONError(
                path=str(self._release_json_file),
            ) from exc

        try:
            return ReleaseFileModel.model_validate(parsed_json)
        except ValidationError as exc:
            raise ReleaseFileSchemaError(
                path=str(self._release_json_file),
                validation_error_message=format_validation_error(exc),
            ) from exc
