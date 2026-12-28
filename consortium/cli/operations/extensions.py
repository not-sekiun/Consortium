import ast
import importlib
import json
import pathlib
import sys
import tomllib
from dataclasses import dataclass, field
from typing import Any, Literal

from consortium.cli.context import CLIContext
from consortium.cli.operations import manifests
from consortium.cli.operations.bundles import find_bundle_directory, read_bundle
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)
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
class UninstallPlan:
    targets: list[DiscoveredExtension | DiscoveredBundle]
    # The label of every installed extension by its identifier, `None` where it cannot be
    # read. Empty when no data is to be cleared.
    labels: dict[str, str | None] = field(default_factory=dict)
    # The labels that have stored data.
    stored_labels: list[str] = field(default_factory=list)


@dataclass
class UninstallResult(BatchResult):
    # The labels whose stored data was deleted.
    cleared_data: list[str] = field(default_factory=list)
    # The extensions whose label could not be read, so data that may be theirs was kept.
    unknown_labels: list[str] = field(default_factory=list)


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


def _read_label(extension: DiscoveredExtension) -> str | None:
    # Reads the label from the source, because importing an extension runs its code.
    # Returns `None` unless the entry-point class sets it to a plain string itself.
    if extension.entry_point is None:
        return None
    module_name, symbol = extension.entry_point.split(":", 1)
    module_file = extension.directory.joinpath(*module_name.split(".")).with_suffix(
        ".py"
    )
    try:
        module = ast.parse(module_file.read_bytes())
    except OSError, SyntaxError, ValueError:
        return None
    # Everything in the class that sets `label`, nested or not. More than one leaves open
    # which of them counts.
    assignments = [
        node
        for extension_class in module.body
        if isinstance(extension_class, ast.ClassDef) and extension_class.name == symbol
        for node in ast.walk(extension_class)
        if isinstance(node, ast.Name)
        and node.id == "label"
        and isinstance(node.ctx, ast.Store)
    ]
    if len(assignments) != 1:
        return None
    for extension_class in module.body:
        if not isinstance(extension_class, ast.ClassDef):
            continue
        for statement in extension_class.body:
            match statement:
                case (
                    ast.Assign(
                        targets=[ast.Name() as target],
                        value=ast.Constant(value=str() as label),
                    )
                    | ast.AnnAssign(
                        target=ast.Name() as target,
                        value=ast.Constant(value=str() as label),
                    )
                ) if target is assignments[0]:
                    return label
    return None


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


async def plan_uninstall(
    context: CLIContext, selectors: list[str], keep_data: bool
) -> UninstallPlan:
    """Finds what to remove for the selectors, and which labels have stored data."""
    directory = context.paths_service.extensions_directory
    plan = UninstallPlan(
        targets=resolve_uninstall_targets(
            extensions_directory=directory, selectors=selectors
        )
    )
    if keep_data:
        return plan
    # Imported here because it loads SQLAlchemy, which the other commands do without.
    from consortium.server.database.engine import is_in_memory_sqlite_url

    database_url = context.load_server_config().database.url
    # Nothing outlives the server in an in-memory database.
    if database_url is None or is_in_memory_sqlite_url(url=database_url):
        return plan
    plan.labels = {
        extension.identifier: _read_label(extension=extension)
        for extension in discover_extensions(extensions_directory=directory)
    }
    if any(
        plan.labels.get(extension.identifier) is not None
        for extension in _extensions_of(targets=plan.targets)
    ):
        try:
            plan.stored_labels = await list_data(context=context)
        except CLIOperationError as error:
            raise CLIOperationError(
                f"{error} Nothing was uninstalled. Pass --keep-data to uninstall "
                "without clearing stored data."
            ) from error
    return plan


def _extensions_of(
    targets: list[DiscoveredExtension | DiscoveredBundle],
) -> list[DiscoveredExtension]:
    return [
        extension
        for target in targets
        for extension in (
            target.extensions if isinstance(target, DiscoveredBundle) else [target]
        )
    ]


def labels_to_clear(
    plan: UninstallPlan, targets: list[DiscoveredExtension | DiscoveredBundle]
) -> list[str]:
    """Returns the labels whose stored data goes when the targets are removed.

    The data of a label that an extension outside the targets has too is kept: it is
    that extension's data as well. While the label of any of them cannot be read, it could
    be any label, so everything is kept.
    """
    removed = {extension.identifier for extension in _extensions_of(targets=targets)}
    removed_labels = {
        label for identifier, label in plan.labels.items() if identifier in removed
    }
    kept_labels = {
        label for identifier, label in plan.labels.items() if identifier not in removed
    }
    if None in kept_labels:
        return []
    return [
        label
        for label in plan.stored_labels
        if label in removed_labels and label not in kept_labels
    ]


async def uninstall(
    context: CLIContext, plan: UninstallPlan, dry_run: bool = False
) -> UninstallResult:
    """Removes the targets of the plan, then clears the stored data that goes with them.

    It takes the plan, not the selectors, so that what is removed is what the user
    confirmed, even if the extensions directory has changed since.
    """
    result = UninstallResult()
    removed = []
    for target in plan.targets:
        try:
            if not dry_run:
                rmtree_clearing_readonly(path=target.directory)
        except OSError as error:
            result.failures.append(
                ItemFailure(identifier=target.identifier, error=str(error))
            )
            continue
        removed.append(target)
        result.successes.append(ItemSuccess(identifier=target.identifier, changed=True))
        if isinstance(target, DiscoveredBundle):
            result.successes.extend(
                ItemSuccess(identifier=extension.identifier, changed=True)
                for extension in target.extensions
            )
    if plan.labels:
        # Extensions installed since the plan was made keep their data too.
        for extension in discover_extensions(
            extensions_directory=context.paths_service.extensions_directory
        ):
            if extension.identifier not in plan.labels:
                plan.labels[extension.identifier] = _read_label(extension=extension)
    removed_identifiers = {
        extension.identifier for extension in _extensions_of(targets=removed)
    }
    removed_have_data = any(
        plan.labels.get(identifier) in plan.stored_labels
        for identifier in removed_identifiers
    )
    result.unknown_labels = [
        identifier
        for identifier, label in plan.labels.items()
        if label is None and (identifier in removed_identifiers or removed_have_data)
    ]
    labels = labels_to_clear(plan=plan, targets=removed)
    if labels:
        cleared = await _clear_labels(context=context, labels=labels, dry_run=dry_run)
        result.cleared_data = [item.identifier for item in cleared.successes]
        result.failures.extend(cleared.failures)
    return result


async def list_data(context: CLIContext) -> list[str]:
    """Returns the labels that have stored data, installed or not."""
    try:
        services = await context.open_database()
        return await services.extension_store.get_all_namespaces()
    except BaseServiceError as error:
        raise CLIOperationError(error.message or str(error)) from error


async def resolve_data_labels(context: CLIContext, labels: list[str]) -> list[str]:
    """Returns the labels without repeats, once each is known to have stored data."""
    stored_labels = await list_data(context=context)
    unknown = [label for label in labels if label not in stored_labels]
    if unknown:
        raise CLIUsageError(
            f"No stored data for {', '.join(unknown)}. Labels with stored data: "
            f"{', '.join(stored_labels) or 'none'}."
        )
    return list(dict.fromkeys(labels))


async def clear_data(
    context: CLIContext, labels: list[str], dry_run: bool = False
) -> BatchResult:
    """Deletes everything stored under the labels."""
    labels = await resolve_data_labels(context=context, labels=labels)
    return await _clear_labels(context=context, labels=labels, dry_run=dry_run)


async def _clear_labels(
    context: CLIContext, labels: list[str], dry_run: bool
) -> BatchResult:
    result = BatchResult()
    for label in labels:
        try:
            if not dry_run:
                services = await context.open_database()
                await services.extension_store.delete_namespace(namespace=label)
        except BaseServiceError as error:
            result.failures.append(
                ItemFailure(
                    identifier=label,
                    error=f"Its stored data was not cleared: {error.message or error}",
                )
            )
            continue
        result.successes.append(ItemSuccess(identifier=label, changed=True))
    return result
