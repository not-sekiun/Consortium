import json
import pathlib
import re
import subprocess
from dataclasses import dataclass
from typing import get_args

from consortium.cli.operations.installation import (
    resolve_destination,
    stage_and_place_directory,
    validate_destination_name,
)
from consortium.cli.operations.manifests import write_manifest
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.exceptions.service_exceptions.release_service_exceptions import (
    ReleaseServiceError,
)
from consortium.server.models.extension_models import (
    ExtensionManifestModel,
    ExtensionType,
)
from consortium.server.services.extensions.extension_discovery import (
    EXTENSION_DIRECTORIES,
)
from consortium.server.services.release_service import ReleaseService

TEMPLATES = pathlib.Path(__file__).resolve().parent.parent / "templates"
TYPE_FILES = {
    "plugin": ["plugin.py"],
    "event-hook": ["event_hook.py"],
    "listener": ["listener_template.py", "listener.py"],
    "agent": ["agent_template.py", "agent_generator.py"],
    "agent-handler": ["agent_handler.py"],
}
ENTRY_POINTS = {
    "plugin": "plugin:Plugin",
    "event-hook": "event_hook:EventHook",
    "listener": "listener_template:ListenerTemplate",
    "agent": "agent_template:AgentTemplate",
    "agent-handler": "agent_handler:AgentHandler",
}


@dataclass
class ScaffoldResult:
    identifier: str
    destination: pathlib.Path
    files: list[str]
    dry_run: bool
    # The destination is not in the type's category folder.
    outside_category: bool = False


def default_compatible_framework_version(release_json_file: pathlib.Path) -> str:
    try:
        release = ReleaseService(release_json_file=release_json_file).release
    except ReleaseServiceError as error:
        raise CLIOperationError(error.message or str(error)) from error
    return f">={release.version}"


def add_extension_dependencies(
    project_directory: pathlib.Path, dependencies: list[str]
) -> None:
    try:
        subprocess.run(
            [
                "uv",
                "add",
                "--no-sync",
                "--directory",
                str(project_directory),
                "--",
                *dependencies,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise CLIOperationError(
            f"Cannot add dependencies in {project_directory}: {error}"
        ) from error
    # `uv add --no-sync` writes a standalone uv.lock outside the workspace; remove it
    # so the extension matches workspace extensions that ship only pyproject.toml.
    (project_directory / "uv.lock").unlink(missing_ok=True)


def render_template(filename: str, tokens: dict[str, str]) -> str:
    template = (TEMPLATES / (filename + ".tmpl")).read_text(encoding="utf-8")
    # Replace once so user strings containing template tokens stay literal.
    return re.sub(r"%%([A-Z_]+)%%", lambda match: tokens[match[1]], template)


def create_extension(
    extensions_directory: pathlib.Path,
    extension_type: ExtensionType,
    name: str,
    compatible_framework_version: str,
    label: str | None = None,
    description: str = "",
    version: str = "0.1.0",
    authors: list[str] | None = None,
    dependencies: list[str] | None = None,
    autostart: bool = False,
    event_types: list[str] | None = None,
    destination_override: str | None = None,
    dry_run: bool = False,
) -> ScaffoldResult:
    if extension_type not in get_args(ExtensionType):
        raise CLIUsageError(f"Unsupported extension type: {extension_type}")
    if autostart and extension_type != "plugin":
        raise CLIUsageError("--autostart is only supported for plugins.")
    if event_types and extension_type != "event-hook":
        raise CLIUsageError("--event-type is only supported for event hooks.")
    if event_types:
        from consortium.framework.event_hooks import EventType

        if any(value not in EventType.__members__ for value in event_types):
            raise CLIUsageError("Unknown event type. Use an EventType member name.")
    # Display names are arbitrary text; only the derived folder is an identifier.
    if any(token in name for token in ("/", "\\", "..")):
        raise CLIUsageError("Extension name must not contain paths or '..'.")
    folder = re.sub(r"\W+", "_", name, flags=re.UNICODE).strip("_").lower()
    folder = validate_destination_name(name=folder)
    category = EXTENSION_DIRECTORIES[extension_type]
    resolved_label = label if label is not None else f"consortium.{category}.{folder}"
    from consortium.framework._core.extensions import is_valid_extension_label

    if not is_valid_extension_label(resolved_label):
        raise CLIUsageError(
            f"Invalid extension label '{resolved_label}'. A label may contain only "
            "ASCII letters, digits, '.', '_' and '-', and must start and end with a "
            "letter or digit. Pass --label to choose one."
        )
    destination, outside_category = resolve_destination(
        extensions_directory=extensions_directory,
        extension_type=extension_type,
        folder=folder,
        destination=destination_override,
    )
    if not destination.parent.resolve().is_relative_to(extensions_directory.resolve()):
        raise CLIOperationError(
            f"Destination escapes extensions directory: {destination}"
        )
    if destination.exists() or destination.is_symlink():
        raise CLIOperationError(f"Destination already exists: {destination}")
    values = {
        "LABEL": resolved_label,
        "NAME": name,
        "DESCRIPTION": description,
        "VERSION": version,
        "COMPAT": compatible_framework_version,
        "TYPE_NAME": folder,
        # What `create agent-handler` labels a handler of the same name, so an agent and
        # a handler created with one name go together.
        "HANDLER_LABEL": f"consortium.{EXTENSION_DIRECTORIES['agent-handler']}.{folder}",
    }
    tokens = {key: repr(value) for key, value in values.items()}
    tokens.update(
        AUTHORS=repr(set(authors or [])) if authors else "set()",
        AUTOSTART=repr(autostart),
        EVENT_TYPES="{"
        + ", ".join("EventType." + value for value in event_types or [])
        + "}"
        if event_types
        else "set()",
    )
    files = {
        filename: render_template(filename=filename, tokens=tokens)
        for filename in TYPE_FILES[extension_type]
    }
    readme_tokens = {**values, "TYPE_DISPLAY": extension_type}
    files["README.md"] = render_template(filename="README.md", tokens=readme_tokens)
    files["__init__.py"] = ""
    if dependencies:
        files["pyproject.toml"] = render_template(
            filename="pyproject.toml",
            tokens={
                "PROJECT_NAME": json.dumps(
                    f"consortium-{folder.replace('_', '-')}-{extension_type}"
                )
            },
        )
    result = ScaffoldResult(
        identifier=destination.relative_to(extensions_directory).as_posix(),
        destination=destination,
        files=sorted([*files, "manifest.json"]),
        dry_run=dry_run,
        outside_category=outside_category,
    )
    if dry_run:
        return result
    manifest = ExtensionManifestModel(
        entry_point=ENTRY_POINTS[extension_type], enabled=True, type=extension_type
    )

    def populate(staged: pathlib.Path) -> None:
        for filename, content in files.items():
            (staged / filename).write_text(content, encoding="utf-8")
        write_manifest(manifest_path=staged / "manifest.json", manifest=manifest)
        if dependencies:
            add_extension_dependencies(
                project_directory=staged, dependencies=dependencies
            )

    stage_and_place_directory(
        staging_parent=destination.parent, populate=populate, destination=destination
    )
    return result
