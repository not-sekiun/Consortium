import json
import os
import pathlib

from consortium.server.models.extension_models import (
    ExtensionManifestModel,
    ExtensionType,
)

# The file that marks a directory as an extension's root.
MANIFEST_FILE_NAME = "manifest.json"

# The default layout of the extensions directory: the category folder that `extension
# create` and `extension install` put each extension type in. A convention, not a rule:
# the server and the CLI find an extension anywhere and take its kind from its manifest.
EXTENSION_DIRECTORIES: dict[ExtensionType, str] = {
    "plugin": "plugins",
    "event-hook": "event_hooks",
    "listener": "listeners",
    "agent": "agents",
    "agent-handler": "handlers",
}


def _raise_walk_error(error: OSError) -> None:
    raise error


def is_searchable_directory_name(name: str) -> bool:
    """Whether discovery looks inside a directory with this name (it skips hidden
    directories and `__pycache__`)."""
    return not name.startswith(".") and name != "__pycache__"


def _searchable_directories(root: pathlib.Path, directories: list[str]) -> list[str]:
    return sorted(
        name
        for name in directories
        if is_searchable_directory_name(name)
        and not (root / name).is_symlink()
        and not (root / name).is_junction()
    )


def find_extension_manifests(directory: pathlib.Path) -> list[pathlib.Path]:
    """Finds the manifest file of every extension under a directory.

    The server loaders, the dependency syncer and the CLI all discover extensions through
    this one function, so they always agree on what is an extension.

    A directory holding a manifest is an extension's root, and everything beneath it belongs
    to that extension. The search does not descend into it, so a nested manifest (a test
    fixture, or an unrelated file that shares the name) is never mistaken for another
    extension. Directories without a manifest only group extensions and are searched.
    Hidden directories, `__pycache__`, symlinks and junctions are skipped.

    Args:
        directory: The directory to search. It may itself be an extension's root.

    Returns:
        The manifest paths, sorted. Empty if `directory` does not exist.

    Raises:
        OSError: If `directory`, or a directory under it, cannot be read.
    """
    # Not `exists()`: it reports False for any error, so an unreadable directory would
    # pass as an empty one. Only a missing directory has no extensions.
    try:
        directory.stat()
    except FileNotFoundError:
        return []
    manifests = []
    for root, directories, files in os.walk(
        directory, onerror=_raise_walk_error, followlinks=False
    ):
        root_path = pathlib.Path(root)
        if MANIFEST_FILE_NAME in files:
            manifests.append(root_path / MANIFEST_FILE_NAME)
            directories.clear()
            continue
        directories[:] = _searchable_directories(
            root=root_path, directories=directories
        )
    return sorted(manifests)


def _is_extension_manifest(path: pathlib.Path) -> bool:
    try:
        ExtensionManifestModel.model_validate(
            json.loads(path.read_text(encoding="utf-8"))
        )
    # `ValidationError`, `json.JSONDecodeError` and `UnicodeDecodeError` are all
    # `ValueError`s.
    except OSError, ValueError:
        return False
    return True


def find_hidden_extension_manifests(
    extension_directory: pathlib.Path,
) -> list[pathlib.Path]:
    """Finds the extension manifests below an extension's root.

    `find_extension_manifests` never looks inside an extension, so an extension placed inside
    another one by mistake is silently never loaded. This finds them so the loader can warn.
    Only files that are valid extension manifests count: unrelated files that share the
    name, such as a browser extension's manifest shipped as a payload, are not reported.

    Best effort, for a warning only: directories that cannot be read are skipped.

    Args:
        extension_directory: The extension's root directory.

    Returns:
        The hidden manifest paths, sorted.
    """
    hidden = []
    for root, directories, files in os.walk(extension_directory, followlinks=False):
        root_path = pathlib.Path(root)
        directories[:] = _searchable_directories(
            root=root_path, directories=directories
        )
        if root_path == extension_directory or MANIFEST_FILE_NAME not in files:
            continue
        if _is_extension_manifest(path=root_path / MANIFEST_FILE_NAME):
            hidden.append(root_path / MANIFEST_FILE_NAME)
    return sorted(hidden)
