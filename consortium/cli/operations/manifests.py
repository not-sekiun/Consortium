import json
import pathlib
from typing import cast, get_args

from pydantic import ValidationError

from consortium.cli.output import CLIOperationError
from consortium.server.models.extension_models import (
    ExtensionManifestModel,
    ExtensionType,
)
from consortium.server.utils import atomic_write_bytes, format_validation_error

MISSING_TYPE_MESSAGE = (
    "The 'type' field is required, to tell what kind of extension this is, and the "
    "server will not load an extension without it. It is one of: "
    + ", ".join(sorted(get_args(ExtensionType)))
    + "."
)


def read_manifest(
    manifest_path: pathlib.Path, require_type: bool = True
) -> tuple[ExtensionManifestModel | None, str | None]:
    """Reads a manifest the way the server does.

    Args:
        manifest_path: The `manifest.json` to read.
        require_type: Whether a manifest without `type` is invalid, as the server
            treats it. `install` passes `False` to read a source whose type it writes.

    Returns:
        The manifest, or `None` and the reason the manifest is invalid.
    """
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = ExtensionManifestModel.model_validate(data)
    except (OSError, UnicodeError, ValueError) as error:
        message = (
            format_validation_error(exc=error)
            if isinstance(error, ValidationError)
            else str(error)
        )
        return None, message
    if require_type and manifest.type is None:
        return None, MISSING_TYPE_MESSAGE
    return manifest, None


def read_declared_type(manifest_path: pathlib.Path) -> ExtensionType | None:
    """Reads the `type` of a manifest that may be invalid for another reason.

    Returns:
        The type, or `None` if the file cannot be read or does not declare a known type.
    """
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError:
        return None
    declared = data.get("type") if isinstance(data, dict) else None
    if isinstance(declared, str) and declared in get_args(ExtensionType):
        return cast(ExtensionType, declared)
    return None


def write_manifest(
    manifest_path: pathlib.Path, manifest: ExtensionManifestModel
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


def set_manifest_type(
    manifest_path: pathlib.Path, extension_type: ExtensionType
) -> None:
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Manifest must be a JSON object.")
        data["type"] = extension_type
        atomic_write_bytes(
            path=manifest_path, data=(json.dumps(data, indent=4) + "\n").encode("utf-8")
        )
    except (OSError, UnicodeError, ValueError) as error:
        raise CLIOperationError(f"Cannot update {manifest_path}: {error}") from error
