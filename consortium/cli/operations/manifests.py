import json
import pathlib

from pydantic import ValidationError

from consortium.cli.output import CLIOperationError
from consortium.server.models.component_models import (
    ComponentManifestModel,
    ComponentType,
)
from consortium.server.utils import atomic_write_bytes, format_validation_error


def read_manifest(
    manifest_path: pathlib.Path, expected_type: ComponentType | None = None
) -> tuple[ComponentManifestModel | None, str | None]:
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = ComponentManifestModel.model_validate(data)
    except (OSError, UnicodeError, ValueError) as error:
        message = (
            format_validation_error(exc=error)
            if isinstance(error, ValidationError)
            else str(error)
        )
        return None, message
    if (
        manifest.type is not None
        and expected_type is not None
        and manifest.type != expected_type
    ):
        return (
            None,
            f"Manifest type {manifest.type!r} conflicts with directory type {expected_type!r}.",
        )
    return manifest, None


def write_manifest(
    manifest_path: pathlib.Path, manifest: ComponentManifestModel
) -> None:
    data = manifest.model_dump(exclude_none=True)
    try:
        atomic_write_bytes(
            path=manifest_path, data=(json.dumps(data, indent=4) + "\n").encode("utf-8")
        )
    except OSError as error:
        raise CLIOperationError(f"Cannot write {manifest_path}: {error}") from error


def set_manifest_enabled(manifest_path: pathlib.Path, enabled: bool) -> bool:
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Manifest must be a JSON object.")
        if data.get("enabled") is enabled:
            return False
        data["enabled"] = enabled
        atomic_write_bytes(
            path=manifest_path, data=(json.dumps(data, indent=4) + "\n").encode("utf-8")
        )
    except (OSError, UnicodeError, ValueError) as error:
        raise CLIOperationError(f"Cannot update {manifest_path}: {error}") from error
    return True
