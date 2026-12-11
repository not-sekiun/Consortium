import importlib
import json
import pathlib
import sys
import tomllib
from dataclasses import dataclass, field
from typing import Any, Literal

from consortium.cli.operations import manifests
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.extension_discovery import (
    EXTENSION_DIRECTORIES,
    find_extension_manifests,
)
from consortium.server.models.extension_models import ExtensionType
from consortium.server.utils import rmtree_clearing_readonly


@dataclass
class DiscoveredExtension:
    identifier: str
    extension_type: ExtensionType
    directory: pathlib.Path
    manifest_path: pathlib.Path
    enabled: bool | None
    entry_point: str | None
    declared_type: ExtensionType | None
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
class ExtensionDetails:
    extension: DiscoveredExtension
    manifest: Any


def find_manifests(directory: pathlib.Path) -> list[pathlib.Path]:
    try:
        return find_extension_manifests(directory=directory)
    except OSError as error:
        raise CLIOperationError(str(error)) from error


def discover_extensions(
    extensions_directory: pathlib.Path,
    extension_type: ExtensionType | None = None,
    state: Literal["enabled", "disabled", "invalid"] | None = None,
) -> list[DiscoveredExtension]:
    extensions = []
    for kind, category in EXTENSION_DIRECTORIES.items():
        if extension_type is not None and extension_type != kind:
            continue
        category_path = extensions_directory / category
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
            extension = DiscoveredExtension(
                identifier=manifest_path.parent.relative_to(
                    extensions_directory
                ).as_posix(),
                extension_type=kind,
                directory=manifest_path.parent,
                manifest_path=manifest_path,
                enabled=manifest.enabled if manifest else None,
                entry_point=manifest.entry_point if manifest else None,
                declared_type=manifest.type if manifest else None,
                valid=manifest is not None,
                error=error,
                dependencies=dependencies,
            )
            if state == "invalid" and extension.valid:
                continue
            if state in ("enabled", "disabled") and (
                not extension.valid or extension.enabled != (state == "enabled")
            ):
                continue
            extensions.append(extension)
    return sorted(extensions, key=lambda extension: extension.identifier)


def resolve_extension(
    extensions_directory: pathlib.Path, selector: str
) -> DiscoveredExtension:
    extensions = discover_extensions(extensions_directory=extensions_directory)
    normalized = selector.replace("\\", "/").rstrip("/")
    for extension in extensions:
        if extension.identifier == normalized:
            return extension
    matches = [
        extension for extension in extensions if extension.directory.name == normalized
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise CLIUsageError(
            f"Ambiguous extension {selector!r}: "
            + ", ".join(extension.identifier for extension in matches)
        )
    raise CLIUsageError(f"Extension {selector!r} was not found.")


def get_extension_details(
    extensions_directory: pathlib.Path, selector: str
) -> ExtensionDetails:
    extension = resolve_extension(
        extensions_directory=extensions_directory, selector=selector
    )
    try:
        data = json.loads(extension.manifest_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError:
        data = None
    return ExtensionDetails(extension=extension, manifest=data)


def load_extension_metadata(
    extension: DiscoveredExtension, consortium_root: pathlib.Path
) -> dict[str, Any]:
    if not extension.valid or extension.entry_point is None:
        raise CLIOperationError(extension.error or "Invalid extension manifest.")
    original_path = sys.path[:]
    try:
        module_name, symbol = extension.entry_point.split(":", 1)
        module_file = extension.directory.joinpath(*module_name.split(".")).with_suffix(
            ".py"
        )
        relative = module_file.resolve().relative_to(consortium_root.resolve())
        if not module_file.resolve().is_relative_to(extension.directory.resolve()):
            raise ValueError("Entry point escapes the extension directory.")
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
        extension_class = getattr(module, symbol)
        fields = [
            "label",
            "name",
            "description",
            "version",
            "compatible_framework_version",
            "authors",
            "extension_dependencies",
            "autostart",
            "event_types",
        ]
        return {
            name: getattr(extension_class, name)
            for name in fields
            if hasattr(extension_class, name)
        }
    except (Exception, SystemExit) as error:
        raise CLIOperationError(
            f"Cannot load {extension.identifier}: {error}"
        ) from error
    finally:
        sys.path[:] = original_path


def resolve_extensions(
    extensions_directory: pathlib.Path, selectors: list[str]
) -> list[DiscoveredExtension]:
    resolved = {}
    for selector in selectors:
        extension = resolve_extension(
            extensions_directory=extensions_directory, selector=selector
        )
        resolved.setdefault(extension.identifier, extension)
    return list(resolved.values())


def set_extensions_enabled(
    extensions_directory: pathlib.Path,
    selectors: list[str],
    enabled: bool,
    dry_run: bool = False,
) -> BatchResult:
    extensions = resolve_extensions(
        extensions_directory=extensions_directory, selectors=selectors
    )
    result = BatchResult()
    for extension in extensions:
        try:
            if not extension.valid:
                raise CLIOperationError(extension.error or "Invalid manifest.")
            changed = (
                extension.enabled != enabled
                if dry_run
                else manifests.set_manifest_enabled(
                    manifest_path=extension.manifest_path, enabled=enabled
                )
            )
            result.successes.append(
                ItemSuccess(identifier=extension.identifier, changed=changed)
            )
        except CLIOperationError as error:
            result.failures.append(
                ItemFailure(identifier=extension.identifier, error=str(error))
            )
    return result


def uninstall_extensions(
    extensions_directory: pathlib.Path, selectors: list[str], dry_run: bool = False
) -> BatchResult:
    extensions = resolve_extensions(
        extensions_directory=extensions_directory, selectors=selectors
    )
    result = BatchResult()
    for extension in extensions:
        try:
            if not dry_run:
                rmtree_clearing_readonly(path=extension.directory)
            result.successes.append(
                ItemSuccess(identifier=extension.identifier, changed=True)
            )
        except OSError as error:
            result.failures.append(
                ItemFailure(identifier=extension.identifier, error=str(error))
            )
    return result
