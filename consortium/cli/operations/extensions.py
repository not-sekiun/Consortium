import importlib
import json
import pathlib
import sys
import tomllib
from dataclasses import dataclass, field
from typing import Any, Literal

from consortium.cli.operations import manifests
from consortium.cli.operations.bundles import find_bundle_directory, read_bundle
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.models.extension_models import ExtensionType
from consortium.server.services.extensions.extension_discovery import (
    find_extension_manifests,
)
from consortium.server.utils.filesystem_utils import rmtree_clearing_readonly


@dataclass
class DiscoveredExtension:
    identifier: str
    # The `type` the manifest declares. `None` when it declares none the server knows,
    # which makes the extension invalid.
    extension_type: ExtensionType | None
    directory: pathlib.Path
    manifest_path: pathlib.Path
    enabled: bool | None
    entry_point: str | None
    valid: bool
    error: str | None
    dependencies: list[str]
    # The identifier of the bundle the extension is in.
    bundle: str | None


@dataclass
class DiscoveredBundle:
    identifier: str
    directory: pathlib.Path
    # `None` when the bundle file is invalid. The bundle is still one unit.
    name: str | None
    description: str | None
    error: str | None
    extensions: list[DiscoveredExtension]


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
    """Lists every extension under the extensions directory.

    The whole directory is walked once with the server's own discovery, whatever the
    folder layout, and each extension's kind is the `type` its manifest declares.
    """
    extensions = []
    for manifest_path in find_manifests(directory=extensions_directory):
        manifest, error = manifests.read_manifest(manifest_path=manifest_path)
        kind = (
            manifest.type
            if manifest
            else manifests.read_declared_type(manifest_path=manifest_path)
        )
        if extension_type is not None and extension_type != kind:
            continue
        dependencies = []
        try:
            data = tomllib.loads(
                (manifest_path.parent / "pyproject.toml").read_text(encoding="utf-8")
            )
            values = data.get("project", {}).get("dependencies", [])
            if isinstance(values, list) and all(
                isinstance(value, str) for value in values
            ):
                dependencies = values
        except OSError, UnicodeError, ValueError, AttributeError:
            pass
        bundle_directory = find_bundle_directory(
            directory=manifest_path.parent, root=extensions_directory
        )
        extension = DiscoveredExtension(
            identifier=manifest_path.parent.relative_to(
                extensions_directory
            ).as_posix(),
            extension_type=kind,
            directory=manifest_path.parent,
            manifest_path=manifest_path,
            enabled=manifest.enabled if manifest else None,
            entry_point=manifest.entry_point if manifest else None,
            valid=manifest is not None,
            error=error,
            dependencies=dependencies,
            # The extensions directory itself is never a bundle: uninstalling it would
            # remove every extension.
            bundle=bundle_directory.relative_to(extensions_directory).as_posix()
            if bundle_directory not in (None, extensions_directory)
            else None,
        )
        if state == "invalid" and extension.valid:
            continue
        if state in ("enabled", "disabled") and (
            not extension.valid or extension.enabled != (state == "enabled")
        ):
            continue
        extensions.append(extension)
    return sorted(extensions, key=lambda extension: extension.identifier)


def discover_targets(
    extensions_directory: pathlib.Path,
) -> list[DiscoveredExtension | DiscoveredBundle]:
    """Lists every extension under the extensions directory, then every bundle."""
    extensions = discover_extensions(extensions_directory=extensions_directory)
    bundle_extensions: dict[str, list[DiscoveredExtension]] = {}
    for extension in extensions:
        if extension.bundle is not None:
            bundle_extensions.setdefault(extension.bundle, []).append(extension)
    bundles = []
    for identifier, members in bundle_extensions.items():
        directory = extensions_directory / identifier
        name = description = error = None
        try:
            bundle = read_bundle(bundle_directory=directory)
            name, description = bundle.name, bundle.description
        except CLIOperationError as exc:
            error = str(exc)
        bundles.append(
            DiscoveredBundle(
                identifier=identifier,
                directory=directory,
                name=name,
                description=description,
                error=error,
                extensions=members,
            )
        )
    return [*extensions, *bundles]


def resolve_target(
    targets: list[DiscoveredExtension | DiscoveredBundle], selector: str
) -> DiscoveredExtension | DiscoveredBundle:
    """Finds the one extension or bundle that a path or a short name stands for."""
    normalized = selector.replace("\\", "/").rstrip("/")
    for target in targets:
        if target.identifier == normalized:
            return target
    matches = [target for target in targets if target.directory.name == normalized]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise CLIUsageError(
            f"Ambiguous extension {selector!r}: "
            + ", ".join(target.identifier for target in matches)
        )
    raise CLIUsageError(f"Extension {selector!r} was not found.")


def resolve_extension(
    extensions_directory: pathlib.Path, selector: str
) -> DiscoveredExtension:
    target = resolve_target(
        targets=discover_targets(extensions_directory=extensions_directory),
        selector=selector,
    )
    if isinstance(target, DiscoveredBundle):
        raise CLIUsageError(
            f"{target.identifier} is a bundle; name one of its extensions: "
            + ", ".join(extension.identifier for extension in target.extensions)
        )
    return target


def get_extension_details(extension: DiscoveredExtension) -> ExtensionDetails:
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
    """Finds the extensions the selectors stand for. A bundle stands for all of its own."""
    targets = discover_targets(extensions_directory=extensions_directory)
    resolved = {}
    for selector in selectors:
        target = resolve_target(targets=targets, selector=selector)
        for extension in (
            target.extensions if isinstance(target, DiscoveredBundle) else [target]
        ):
            resolved.setdefault(extension.identifier, extension)
    return list(resolved.values())


def resolve_uninstall_targets(
    extensions_directory: pathlib.Path, selectors: list[str]
) -> list[DiscoveredExtension | DiscoveredBundle]:
    """Finds what to remove for the selectors.

    A bundle is removed as one folder, so it replaces any of its extensions that are
    selected too. Selecting every extension of a bundle selects the bundle: nothing
    would be left in it.

    Raises:
        CLIUsageError: If a selector matches nothing or several things, or a selected
            bundle has another bundle in its folder.
    """
    targets = discover_targets(extensions_directory=extensions_directory)
    resolved: dict[str, DiscoveredExtension | DiscoveredBundle] = {}
    for selector in selectors:
        target = resolve_target(targets=targets, selector=selector)
        resolved.setdefault(target.identifier, target)
    bundles = [target for target in targets if isinstance(target, DiscoveredBundle)]
    for bundle in bundles:
        # `install` refuses nested bundles, but one can be put there by hand. Its
        # extensions are not the outer bundle's, so they must not go with its folder.
        nested = [
            other.identifier
            for other in bundles
            if bundle.directory in other.directory.parents
        ]
        if nested and bundle.identifier in resolved:
            raise CLIUsageError(
                f"{bundle.identifier} contains another bundle: {', '.join(nested)}. "
                "Uninstall or move that one first."
            )
        identifiers = {extension.identifier for extension in bundle.extensions}
        if bundle.identifier in resolved or (
            not nested and identifiers <= resolved.keys()
        ):
            for identifier in identifiers:
                resolved.pop(identifier, None)
            resolved[bundle.identifier] = bundle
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


def uninstall_targets(
    targets: list[DiscoveredExtension | DiscoveredBundle], dry_run: bool = False
) -> BatchResult:
    """Removes the targets that `resolve_uninstall_targets` found.

    It takes the targets, not the selectors, so that what is removed is what the user
    confirmed, even if the extensions directory has changed since.
    """
    result = BatchResult()
    for target in targets:
        try:
            if not dry_run:
                rmtree_clearing_readonly(path=target.directory)
        except OSError as error:
            result.failures.append(
                ItemFailure(identifier=target.identifier, error=str(error))
            )
            continue
        result.successes.append(ItemSuccess(identifier=target.identifier, changed=True))
        if isinstance(target, DiscoveredBundle):
            result.successes.extend(
                ItemSuccess(identifier=extension.identifier, changed=True)
                for extension in target.extensions
            )
    return result
