import json
import os
import pathlib

from consortium.server.models.component_models import (
    ComponentManifestModel,
    ComponentType,
)

# The file that marks a directory as a component's root.
MANIFEST_FILE_NAME = "manifest.json"

# The category directory under the components directory that holds each component type.
COMPONENT_DIRECTORIES: dict[ComponentType, str] = {
    "plugin": "plugins",
    "event-hook": "event_hooks",
    "listener": "listeners",
    "agent": "agents",
}


def _raise_walk_error(error: OSError) -> None:
    raise error


def _searchable_directories(root: pathlib.Path, directories: list[str]) -> list[str]:
    return sorted(
        name
        for name in directories
        if not name.startswith(".")
        and name != "__pycache__"
        and not (root / name).is_symlink()
        and not (root / name).is_junction()
    )


def find_component_manifests(directory: pathlib.Path) -> list[pathlib.Path]:
    """Finds the manifest file of every component under a directory.

    The server loaders, the dependency syncer and the CLI all discover components through
    this one function, so they always agree on what is a component.

    A directory holding a manifest is a component's root, and everything beneath it belongs
    to that component. The search does not descend into it, so a nested manifest (a test
    fixture, or an unrelated file that shares the name) is never mistaken for another
    component. Directories without a manifest only group components and are searched.
    Hidden directories, `__pycache__`, symlinks and junctions are skipped.

    Args:
        directory: The directory to search. It may itself be a component's root.

    Returns:
        The manifest paths, sorted. Empty if `directory` does not exist.

    Raises:
        OSError: If `directory`, or a directory under it, cannot be read.
    """
    # Not `exists()`: it reports False for any error, so an unreadable directory would
    # pass as an empty one. Only a missing directory has no components.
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


def _is_component_manifest(path: pathlib.Path) -> bool:
    try:
        ComponentManifestModel.model_validate(
            json.loads(path.read_text(encoding="utf-8"))
        )
    # `ValidationError`, `json.JSONDecodeError` and `UnicodeDecodeError` are all
    # `ValueError`s.
    except OSError, ValueError:
        return False
    return True


def find_hidden_component_manifests(
    component_directory: pathlib.Path,
) -> list[pathlib.Path]:
    """Finds the component manifests below a component's root.

    `find_component_manifests` never looks inside a component, so a component placed inside
    another one by mistake is silently never loaded. This finds them so the loader can warn.
    Only files that are valid component manifests count: unrelated files that share the
    name, such as a browser extension's manifest shipped as a payload, are not reported.

    Best effort, for a warning only: directories that cannot be read are skipped.

    Args:
        component_directory: The component's root directory.

    Returns:
        The hidden manifest paths, sorted.
    """
    hidden = []
    for root, directories, files in os.walk(component_directory, followlinks=False):
        root_path = pathlib.Path(root)
        directories[:] = _searchable_directories(
            root=root_path, directories=directories
        )
        if root_path == component_directory or MANIFEST_FILE_NAME not in files:
            continue
        if _is_component_manifest(path=root_path / MANIFEST_FILE_NAME):
            hidden.append(root_path / MANIFEST_FILE_NAME)
    return sorted(hidden)
