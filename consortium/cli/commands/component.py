import argparse
import dataclasses
import enum
import pathlib
import sys
from typing import Any

from consortium.cli.context import CLIContext
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_ERROR,
    EXIT_OK,
    CLIError,
    CLIUsageError,
    emit_json,
    print_error,
)

TYPES = ("plugin", "event-hook", "listener", "agent")


class ComponentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CLIUsageError(message)


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        name="component", help="Manage local framework components"
    )
    parser.set_defaults(handler=handle, component_parser=parser)
    commands = parser.add_subparsers(
        dest="component_command", parser_class=ComponentParser
    )
    for command in (
        "list",
        "show",
        "enable",
        "disable",
        "uninstall",
        "create",
        "install",
    ):
        child = commands.add_parser(name=command)
        child.add_argument(
            "--json", action="store_true", help="Print a JSON result envelope"
        )
        if command == "list":
            child.add_argument("--type", choices=TYPES)
            child.add_argument("--state", choices=("enabled", "disabled", "invalid"))
        elif command == "show":
            child.add_argument("component")
            child.add_argument(
                "--load",
                action="store_true",
                help="Import component code to inspect class metadata",
            )
        elif command in ("enable", "disable", "uninstall"):
            child.add_argument("components", nargs="+")
            if command == "uninstall":
                child.add_argument("--yes", action="store_true")
        elif command == "create":
            child.add_argument("type", nargs="?", choices=TYPES)
            child.add_argument("name", nargs="?")
            for option in (
                "label",
                "description",
                "version",
                "compatible-framework-version",
            ):
                child.add_argument("--" + option)
            for option in ("author", "dependency", "event-type"):
                child.add_argument("--" + option, action="append", default=[])
            child.add_argument(
                "--autostart",
                action="store_true",
                help="Start a plugin automatically (plugins only)",
            )
        else:
            child.add_argument("source", nargs="?")
            child.add_argument("--source-kind", choices=("local", "git", "archive"))
            child.add_argument("--type", choices=TYPES)
            child.add_argument("--select", action="append", default=[])
            child.add_argument("--all", action="store_true")
            child.add_argument("--name")
            child.add_argument("--ref")
            child.add_argument("--allow-invalid", action="store_true")
        if command not in ("list", "show"):
            child.add_argument("--dry-run", action="store_true")
        if command in ("create", "install"):
            child.add_argument("--interactive", action="store_true")


def json_value(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: json_value(value=getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, pathlib.Path):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): json_value(value=item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [json_value(value=item) for item in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [json_value(value=item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def handle(arguments: argparse.Namespace) -> int:
    if arguments.component_command is None:
        arguments.component_parser.print_help()
        return EXIT_OK
    try:
        with CLIContext() as context:
            result = execute(arguments=arguments, context=context)
        if result is None:
            if arguments.json:
                emit_json(ok=False, errors=[{"message": "Cancelled."}])
            return EXIT_CANCELLED
        failures = getattr(result, "failures", [])
        if arguments.json:
            emit_json(
                ok=not failures,
                result=json_value(value=result),
                errors=[json_value(value=error) for error in failures],
            )
        else:
            render_result(arguments=arguments, result=result)
        return EXIT_ERROR if failures else EXIT_OK
    except KeyboardInterrupt:
        if arguments.json:
            emit_json(ok=False, errors=[{"message": "Cancelled."}])
        return EXIT_CANCELLED
    except CLIError as error:
        if arguments.json:
            emit_json(ok=False, errors=[{"message": str(error)}])
        else:
            print_error(message=str(error))
        return error.exit_code


def execute(arguments: argparse.Namespace, context: CLIContext) -> Any:
    from consortium.cli.operations import components, installation

    paths = context.paths_service
    directory = paths.components_directory
    command = arguments.component_command
    if command == "list":
        return components.discover_components(
            components_directory=directory,
            component_type=arguments.type,
            state=arguments.state,
        )
    if command == "show":
        details = components.get_component_details(
            components_directory=directory, selector=arguments.component
        )
        result = json_value(value=details)
        if arguments.load:
            result["metadata"] = components.load_component_metadata(
                component=details.component, consortium_root=paths.consortium_root
            )
        return result
    if command in ("enable", "disable"):
        return components.set_components_enabled(
            components_directory=directory,
            selectors=arguments.components,
            enabled=command == "enable",
            dry_run=arguments.dry_run,
        )
    if command == "uninstall":
        resolved = components.resolve_components(
            components_directory=directory, selectors=arguments.components
        )
        if not arguments.dry_run and not arguments.yes:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                raise CLIUsageError(
                    "Uninstall requires terminal confirmation; pass --yes or --dry-run."
                )
            from consortium.cli.ui import widgets

            if (
                widgets.confirm(
                    message="Uninstall "
                    + ", ".join(item.identifier for item in resolved)
                    + "?",
                    default=False,
                    danger=True,
                )
                is not True
            ):
                return None
        return components.uninstall_components(
            components_directory=directory,
            selectors=arguments.components,
            dry_run=arguments.dry_run,
        )
    if command == "create":
        return create(arguments=arguments, directory=directory)
    if arguments.interactive:
        return interactive_install(arguments=arguments, directory=directory)
    if not arguments.source:
        raise CLIUsageError("install requires <source>; use --interactive for prompts.")
    return installation.install_components(
        components_directory=directory,
        source=arguments.source,
        source_kind=arguments.source_kind,
        component_type=arguments.type,
        selections=arguments.select,
        install_all=arguments.all,
        name=arguments.name,
        ref=arguments.ref,
        allow_invalid=arguments.allow_invalid,
        dry_run=arguments.dry_run,
    )


def create(arguments: argparse.Namespace, directory: pathlib.Path) -> Any:
    from consortium.cli.operations import scaffolding

    if arguments.interactive:
        from consortium.cli.ui import widgets

        widgets.require_interactive_tty(
            direct_command_hint="Pass component create <type> <name> without --interactive."
        )
        if arguments.type is None:
            arguments.type = widgets.select_one(
                message="Component type", options=[(kind, kind) for kind in TYPES]
            )
            if arguments.type is None:
                return None
        if arguments.name is None:
            arguments.name = widgets.prompt_text(message="Component name")
            if arguments.name is None:
                return None
        for field, prompt, default in (
            ("label", "Label", ""),
            ("description", "Description", ""),
            ("version", "Version", "0.1.0"),
            ("compatible_framework_version", "Compatible framework version", ">=0.1.0"),
        ):
            if getattr(arguments, field) is None:
                value = widgets.prompt_text(message=prompt, default=default)
                if value is None:
                    return None
                setattr(arguments, field, value or None)
    if not arguments.type or not arguments.name:
        raise CLIUsageError(
            "create requires <type> and <name>; use --interactive for prompts."
        )
    options = {
        "components_directory": directory,
        "component_type": arguments.type,
        "name": arguments.name,
        "label": arguments.label,
        "description": arguments.description or "",
        "version": arguments.version or "0.1.0",
        "compatible_framework_version": arguments.compatible_framework_version
        or ">=0.1.0",
        "authors": arguments.author,
        "dependencies": arguments.dependency,
        "autostart": arguments.autostart,
        "event_types": arguments.event_type,
    }
    if arguments.interactive:
        plan = scaffolding.create_component(**options, dry_run=True)
        show_plan(result=plan, json_output=arguments.json)
        if (
            widgets.confirm(message="Create these files?", default=True, danger=False)
            is not True
        ):
            return None
    return scaffolding.create_component(**options, dry_run=arguments.dry_run)


def interactive_install(arguments: argparse.Namespace, directory: pathlib.Path) -> Any:
    from consortium.cli.operations import installation
    from consortium.cli.operations.manifests import read_manifest
    from consortium.cli.ui import widgets

    widgets.require_interactive_tty(
        direct_command_hint="Pass component install <source> without --interactive."
    )
    if arguments.select and arguments.all:
        raise CLIUsageError("Use either --select or --all.")
    if arguments.source is None:
        arguments.source = widgets.prompt_text(message="Component source")
        if arguments.source is None:
            return None
    with installation.acquire_source(
        source=arguments.source, source_kind=arguments.source_kind, ref=arguments.ref
    ) as source:
        projects = installation.discover_projects(source_directory=source)
        if not projects:
            raise CLIUsageError("No manifest.json projects were found in the source.")
        if len(projects) > 1 and not arguments.select and not arguments.all:
            arguments.select = widgets.select_many(
                message="Components to install",
                options=[(path, path) for path in projects],
            )
            if not arguments.select:
                return None
        selected = list(dict.fromkeys(arguments.select or list(projects)))
        if arguments.name is not None and len(selected) != 1:
            raise CLIUsageError(
                "--name is only allowed for a single selected component."
            )
        plans = []
        for selection in selected:
            normalized = selection.replace("\\", "/").rstrip("/") or "."
            if normalized not in projects:
                raise CLIUsageError("Unknown --select path: " + selection)
            kind = arguments.type
            manifest, _error = read_manifest(
                manifest_path=projects[normalized] / "manifest.json"
            )
            if kind is None and (manifest is None or manifest.type is None):
                kind = widgets.select_one(
                    message=f"Destination type for {selection}",
                    options=[(value, value) for value in TYPES],
                )
                if kind is None:
                    return None
            name = arguments.name
            if name is None:
                name = widgets.prompt_text(
                    message=f"Destination name for {selection}",
                    default=projects[normalized].name,
                )
                if name is None:
                    return None
            plans.extend(
                installation.plan_installations(
                    components_directory=directory,
                    source_directory=source,
                    component_type=kind,
                    selections=[normalized],
                    install_all=False,
                    name=name,
                    allow_invalid=arguments.allow_invalid,
                )
            )
        if len({plan.destination for plan in plans}) != len(plans):
            raise CLIUsageError(
                "Selected components have duplicate destinations; choose distinct names."
            )
        show_plan(result=plans, json_output=arguments.json)
        if (
            widgets.confirm(
                message="Install these components?", default=True, danger=False
            )
            is not True
        ):
            return None
        return installation.place_installations(
            source_directory=source, plans=plans, dry_run=arguments.dry_run
        )


def show_plan(result: Any, json_output: bool) -> None:
    # Interactive previews go to stderr to keep JSON stdout machine-readable.
    import json

    print(
        json.dumps(json_value(value=result), indent=2),
        file=sys.stderr if json_output else sys.stdout,
    )


def render_result(arguments: argparse.Namespace, result: Any) -> None:
    command = arguments.component_command
    if command == "list":
        for component in result:
            state = (
                "invalid"
                if not component.valid
                else "enabled"
                if component.enabled
                else "disabled"
            )
            print(
                f"{component.identifier}  {component.component_type}  manifest: {state}"
            )
            if component.error:
                print(f"  {component.error}")
    elif hasattr(result, "successes"):
        for item in result.successes:
            if command in ("enable", "disable"):
                verb = "Enabled" if command == "enable" else "Disabled"
                message = (
                    f"{verb} {item.identifier} in its manifest."
                    if item.changed
                    else f"{item.identifier} is already {command}d in its manifest."
                )
            else:
                message = f"{'Uninstalled' if command == 'uninstall' else 'Installed'} {item.identifier}."
            print(("Dry run: " if arguments.dry_run else "") + message)
        for failure in result.failures:
            print_error(message=f"{failure.identifier}: {failure.error}")
    else:
        show_plan(result=result, json_output=False)
