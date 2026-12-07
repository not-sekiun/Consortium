import importlib
import json
import os
import pathlib
import sys
import tomllib
from dataclasses import dataclass, field
from typing import Any, Literal

from consortium.cli.operations import manifests
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.models.component_models import ComponentType
from consortium.server.utils import rmtree_clearing_readonly

COMPONENT_DIRECTORIES: dict[ComponentType, str] = {
    "plugin": "plugins",
    "event-hook": "event_hooks",
    "listener": "listeners",
    "agent": "agents",
}


@dataclass
class DiscoveredComponent:
    identifier: str
    component_type: ComponentType
    directory: pathlib.Path
    manifest_path: pathlib.Path
    enabled: bool | None
    entry_point: str | None
    declared_type: ComponentType | None
    valid: bool
    error: str | None
    dependencies: list[str]


@dataclass
class ItemSuccess:
    identifier: str
    changed: bool


@dataclass
class ItemFailure:
    identifier: str
    error: str


@dataclass
class BatchResult:
    successes: list[ItemSuccess] = field(default_factory=list)
    failures: list[ItemFailure] = field(default_factory=list)


@dataclass
class ComponentDetails:
    component: DiscoveredComponent
    manifest: Any


def find_manifests(directory: pathlib.Path) -> list[pathlib.Path]:
    if not directory.exists():
        return []
    found = []

    def on_error(error: OSError) -> None:
        raise CLIOperationError(str(error)) from error

    for root, directories, files in os.walk(
        directory, onerror=on_error, followlinks=False
    ):
        directories[:] = sorted(
            name
            for name in directories
            if not name.startswith(".")
            and name != "__pycache__"
            and not (pathlib.Path(root) / name).is_symlink()
            and not (pathlib.Path(root) / name).is_junction()
        )
        if "manifest.json" in files:
            found.append(pathlib.Path(root) / "manifest.json")
            # A component root cannot contain nested components; skip subdirs such as
            # test fixtures so they are neither discovered nor treated as multi-projects.
            directories.clear()
    return sorted(found)


def discover_components(
    components_directory: pathlib.Path,
    component_type: ComponentType | None = None,
    state: Literal["enabled", "disabled", "invalid"] | None = None,
) -> list[DiscoveredComponent]:
    components = []
    for kind, category in COMPONENT_DIRECTORIES.items():
        if component_type is not None and component_type != kind:
            continue
        category_path = components_directory / category
        if category_path.is_symlink() or category_path.is_junction():
            continue
        for manifest_path in find_manifests(directory=category_path):
            manifest, error = manifests.read_manifest(
                manifest_path=manifest_path, expected_type=kind
            )
            dependencies = []
            try:
                data = tomllib.loads(
                    (manifest_path.parent / "pyproject.toml").read_text(
                        encoding="utf-8"
                    )
                )
                values = data.get("project", {}).get("dependencies", [])
                if isinstance(values, list) and all(
                    isinstance(value, str) for value in values
                ):
                    dependencies = values
            except OSError, UnicodeError, ValueError, AttributeError:
                pass
            component = DiscoveredComponent(
                identifier=manifest_path.parent.relative_to(
                    components_directory
                ).as_posix(),
                component_type=kind,
                directory=manifest_path.parent,
                manifest_path=manifest_path,
                enabled=manifest.enabled if manifest else None,
                entry_point=manifest.entry_point if manifest else None,
                declared_type=manifest.type if manifest else None,
                valid=manifest is not None,
                error=error,
                dependencies=dependencies,
            )
            if state == "invalid" and component.valid:
                continue
            if state in ("enabled", "disabled") and (
                not component.valid or component.enabled != (state == "enabled")
            ):
                continue
            components.append(component)
    return sorted(components, key=lambda component: component.identifier)


def resolve_component(
    components_directory: pathlib.Path, selector: str
) -> DiscoveredComponent:
    components = discover_components(components_directory=components_directory)
    normalized = selector.replace("\\", "/").rstrip("/")
    for component in components:
        if component.identifier == normalized:
            return component
    matches = [
        component for component in components if component.directory.name == normalized
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise CLIUsageError(
            f"Ambiguous component {selector!r}: "
            + ", ".join(component.identifier for component in matches)
        )
    raise CLIUsageError(f"Component {selector!r} was not found.")


def get_component_details(
    components_directory: pathlib.Path, selector: str
) -> ComponentDetails:
    component = resolve_component(
        components_directory=components_directory, selector=selector
    )
    try:
        data = json.loads(component.manifest_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError:
        data = None
    return ComponentDetails(component=component, manifest=data)


def load_component_metadata(
    component: DiscoveredComponent, consortium_root: pathlib.Path
) -> dict[str, Any]:
    if not component.valid or component.entry_point is None:
        raise CLIOperationError(component.error or "Invalid component manifest.")
    original_path = sys.path[:]
    try:
        module_name, symbol = component.entry_point.split(":", 1)
        module_file = component.directory.joinpath(*module_name.split(".")).with_suffix(
            ".py"
        )
        relative = module_file.resolve().relative_to(consortium_root.resolve())
        if not module_file.resolve().is_relative_to(component.directory.resolve()):
            raise ValueError("Entry point escapes the component directory.")
        if not module_file.is_file():
            raise ValueError(f"Entry-point module not found: {module_file}")
        import_name = ".".join(relative.with_suffix("").parts)
        sys.path.insert(0, str(consortium_root))
        importlib.invalidate_caches()
        module = (
            importlib.reload(sys.modules[import_name])
            if import_name in sys.modules
            else importlib.import_module(import_name)
        )
        component_class = getattr(module, symbol)
        fields = [
            "label",
            "name",
            "description",
            "version",
            "compatible_framework_version",
            "authors",
            "component_dependencies",
            "autostart",
            "event_types",
        ]
        return {
            name: getattr(component_class, name)
            for name in fields
            if hasattr(component_class, name)
        }
    except (Exception, SystemExit) as error:
        raise CLIOperationError(
            f"Cannot load {component.identifier}: {error}"
        ) from error
    finally:
        sys.path[:] = original_path


def resolve_components(
    components_directory: pathlib.Path, selectors: list[str]
) -> list[DiscoveredComponent]:
    resolved = {}
    for selector in selectors:
        component = resolve_component(
            components_directory=components_directory, selector=selector
        )
        resolved.setdefault(component.identifier, component)
    return list(resolved.values())


def set_components_enabled(
    components_directory: pathlib.Path,
    selectors: list[str],
    enabled: bool,
    dry_run: bool = False,
) -> BatchResult:
    components = resolve_components(
        components_directory=components_directory, selectors=selectors
    )
    result = BatchResult()
    for component in components:
        try:
            if not component.valid:
                raise CLIOperationError(component.error or "Invalid manifest.")
            changed = (
                component.enabled != enabled
                if dry_run
                else manifests.set_manifest_enabled(
                    manifest_path=component.manifest_path, enabled=enabled
                )
            )
            result.successes.append(
                ItemSuccess(identifier=component.identifier, changed=changed)
            )
        except CLIOperationError as error:
            result.failures.append(
                ItemFailure(identifier=component.identifier, error=str(error))
            )
    return result


def uninstall_components(
    components_directory: pathlib.Path, selectors: list[str], dry_run: bool = False
) -> BatchResult:
    components = resolve_components(
        components_directory=components_directory, selectors=selectors
    )
    result = BatchResult()
    for component in components:
        try:
            if not dry_run:
                rmtree_clearing_readonly(path=component.directory)
            result.successes.append(
                ItemSuccess(identifier=component.identifier, changed=True)
            )
        except OSError as error:
            result.failures.append(
                ItemFailure(identifier=component.identifier, error=str(error))
            )
    return result
