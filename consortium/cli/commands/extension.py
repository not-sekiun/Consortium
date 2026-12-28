import argparse
import asyncio
import pathlib
import sys
from collections.abc import Awaitable, Callable
from typing import Any, get_args

from rich.text import Text

from consortium.cli.commands.common import (
    CLIArgumentParser,
    add_dry_run_option,
    add_interactive_option,
    add_json_option,
    add_verbose_option_to_direct_commands,
    add_yes_option,
    json_value,
)
from consortium.cli.context import CLIContext
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_ERROR,
    EXIT_OK,
    CLIError,
    CLIUsageError,
    emit_json,
    extension_status,
    print_error,
    print_fields,
    print_line,
    print_listing,
    print_note,
    status_text,
    supports_layout,
)
from consortium.server.models.extension_models import ExtensionType

TYPES = get_args(ExtensionType)
DESTINATION_HELP = (
    "Place the extension at this path instead of the default category folder, "
    "relative to the extensions directory or absolute inside it. Allowed but "
    "discouraged: folders are a convention, and the server loads an extension "
    "wherever it is."
)
SERVER_CONFIG_HELP = (
    "Server configuration file naming the database to use. Defaults to "
    "data/server/server_config.yaml."
)
LIVE_SERVER_NOTE = (
    "A running server keeps its extensions loaded until it restarts, so they can store "
    "data again until then."
)


def _add_server_config_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-s", "--server-config", metavar="PATH", help=SERVER_CONFIG_HELP
    )


def _register_browse_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="browse", help="Browse extensions interactively")
    parser.add_argument("--type", choices=TYPES)


def _register_list_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="list", help="List installed extensions")
    parser.add_argument("--type", choices=TYPES)
    parser.add_argument("--state", choices=("enabled", "disabled", "invalid"))
    add_json_option(parser=parser)


def _register_show_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="show", help="Show details for one extension")
    parser.add_argument("extension")
    parser.add_argument(
        "--load",
        action="store_true",
        help="Import extension code to inspect class metadata",
    )
    add_json_option(parser=parser)


def _register_enable_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="enable", help="Enable extensions in their manifests"
    )
    parser.add_argument("extensions", nargs="+")
    add_dry_run_option(parser=parser)
    add_json_option(parser=parser)


def _register_disable_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="disable", help="Disable extensions in their manifests"
    )
    parser.add_argument("extensions", nargs="+")
    add_dry_run_option(parser=parser)
    add_json_option(parser=parser)


def _register_uninstall_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="uninstall",
        help="Remove installed extension directories and the data they stored",
    )
    parser.add_argument("extensions", nargs="+")
    parser.add_argument(
        "--keep-data",
        action="store_true",
        help="Keep what the extensions stored in the database, for example to upgrade",
    )
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_list_data_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="list-data",
        help="List the labels of extensions that have stored data, installed or not",
    )
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_clear_data_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="clear-data", help="Delete the data extensions stored in the database"
    )
    parser.add_argument(
        "labels", nargs="+", metavar="label", help="Label, as list-data shows it"
    )
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_create_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="create", help="Scaffold a new extension")
    parser.add_argument("type", nargs="?", choices=TYPES)
    parser.add_argument("name", nargs="?")
    parser.add_argument("--label")
    parser.add_argument("--description")
    parser.add_argument("--version")
    parser.add_argument("--compatible-framework-version")
    parser.add_argument("--author", action="append", default=[])
    parser.add_argument("--dependency", action="append", default=[])
    parser.add_argument("--event-type", action="append", default=[])
    parser.add_argument("--destination", metavar="PATH", help=DESTINATION_HELP)
    parser.add_argument(
        "--autostart",
        action="store_true",
        help="Start a plugin automatically (plugins only)",
    )
    add_interactive_option(parser=parser)
    add_dry_run_option(parser=parser)
    add_json_option(parser=parser)


def _register_install_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="install", help="Install extensions from a local, git, or archive source"
    )
    parser.add_argument("source", nargs="?")
    parser.add_argument("--source-kind", choices=("local", "git", "archive"))
    parser.add_argument("--select", action="append", default=[])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--destination", metavar="PATH", help=DESTINATION_HELP)
    parser.add_argument("--ref")
    parser.add_argument("--allow-invalid", action="store_true")
    add_interactive_option(parser=parser)
    add_dry_run_option(parser=parser)
    add_json_option(parser=parser)


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        name="extension", help="Manage local framework extensions"
    )
    parser.set_defaults(handler=handle, extension_parser=parser)
    commands = parser.add_subparsers(
        dest="extension_command", parser_class=CLIArgumentParser
    )

    _register_list_parser(commands=commands)
    _register_browse_parser(commands=commands)
    _register_show_parser(commands=commands)
    _register_enable_parser(commands=commands)
    _register_disable_parser(commands=commands)
    _register_uninstall_parser(commands=commands)
    _register_list_data_parser(commands=commands)
    _register_clear_data_parser(commands=commands)
    _register_create_parser(commands=commands)
    _register_install_parser(commands=commands)
    add_verbose_option_to_direct_commands(commands=commands)


def handle(arguments: argparse.Namespace) -> int:
    if arguments.extension_command in (None, "browse"):
        from consortium.cli.ui import extension_browser

        with CLIContext() as context:
            return extension_browser.run_extension_browser(
                context=context, initial_type=getattr(arguments, "type", None)
            )
    try:
        with CLIContext(
            verbose=arguments.verbose,
            server_config_path=getattr(arguments, "server_config", None),
        ) as context:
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


def run_async(
    context: CLIContext, execute: Callable[[CLIContext], Awaitable[Any]]
) -> Any:
    async def main() -> Any:
        # The context disposes the database on this same event loop.
        async with context:
            return await execute(context)

    return asyncio.run(main())


def _confirm(message: str) -> bool:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise CLIUsageError(
            "Confirmation is required; pass --yes (or --dry-run to preview)."
        )
    from consortium.cli.ui import widgets

    return widgets.confirm(message=message, default=False, danger=True) is True


def uninstall_prompt(plan: Any) -> str:
    """Asks to confirm an uninstall, saying what each bundle involved loses or keeps,
    and whose stored data goes."""
    from consortium.cli.operations.extensions import DiscoveredBundle, labels_to_clear

    names = []
    partial_bundles = {}
    for target in plan.targets:
        if isinstance(target, DiscoveredBundle):
            contents = ", ".join(
                extension.directory.relative_to(target.directory).as_posix()
                for extension in target.extensions
            )
            names.append(f"{target.identifier} (whole bundle: {contents})")
        else:
            names.append(target.identifier)
            if target.bundle is not None:
                partial_bundles[target.bundle] = None
    message = "Uninstall " + ", ".join(names) + "?"
    if partial_bundles:
        message += (
            f" The rest of {', '.join(partial_bundles)} stays installed and may depend "
            "on what is removed."
        )
    labels = labels_to_clear(plan=plan, targets=plan.targets)
    if labels:
        message += (
            f" This also deletes the data stored by {', '.join(labels)}. To keep it, "
            "cancel and use --keep-data."
        )
    return message


def execute(arguments: argparse.Namespace, context: CLIContext) -> Any:
    from consortium.cli.operations import extensions, installation

    paths = context.paths_service
    directory = paths.extensions_directory
    command = arguments.extension_command
    if command == "list":
        return extensions.discover_extensions(
            extensions_directory=directory,
            extension_type=arguments.type,
            state=arguments.state,
        )
    if command == "show":
        if arguments.load:
            target = extensions.resolve_extension(
                extensions_directory=directory, selector=arguments.extension
            )
        else:
            target = extensions.resolve_target(
                targets=extensions.discover_targets(extensions_directory=directory),
                selector=arguments.extension,
            )
        if isinstance(target, extensions.DiscoveredBundle):
            return json_value(value=target)
        details = extensions.get_extension_details(extension=target)
        result = json_value(value=details)
        if arguments.load:
            result["metadata"] = extensions.load_extension_metadata(
                extension=details.extension, consortium_root=paths.consortium_root
            )
        return result
    if command in ("enable", "disable"):
        return extensions.set_extensions_enabled(
            extensions_directory=directory,
            selectors=arguments.extensions,
            enabled=command == "enable",
            dry_run=arguments.dry_run,
        )
    if command == "uninstall":
        plan = run_async(
            context=context,
            execute=lambda context: extensions.plan_uninstall(
                context=context,
                selectors=arguments.extensions,
                keep_data=arguments.keep_data,
            ),
        )
        if not (arguments.dry_run or arguments.yes) and not _confirm(
            message=uninstall_prompt(plan=plan)
        ):
            return None
        return run_async(
            context=context,
            execute=lambda context: extensions.uninstall(
                context=context, plan=plan, dry_run=arguments.dry_run
            ),
        )
    if command == "list-data":
        return run_async(context=context, execute=extensions.list_data)
    if command == "clear-data":
        # The labels are checked before asking, so a command that would fail never asks.
        labels = run_async(
            context=context,
            execute=lambda context: extensions.resolve_data_labels(
                context=context, labels=arguments.labels
            ),
        )
        if not (arguments.dry_run or arguments.yes) and not _confirm(
            message=f"Delete the data stored by {', '.join(labels)}?"
        ):
            return None
        return run_async(
            context=context,
            execute=lambda context: extensions.clear_data(
                context=context, labels=labels, dry_run=arguments.dry_run
            ),
        )
    if command == "create":
        return create(
            arguments=arguments,
            directory=directory,
            release_json_file=paths.release_json_file,
        )
    if arguments.interactive:
        return interactive_install(arguments=arguments, directory=directory)
    if not arguments.source:
        raise CLIUsageError("install requires <source>; use --interactive for prompts.")
    return installation.install_extensions(
        extensions_directory=directory,
        source=arguments.source,
        source_kind=arguments.source_kind,
        selections=arguments.select,
        install_all=arguments.all,
        name=arguments.name,
        ref=arguments.ref,
        allow_invalid=arguments.allow_invalid,
        destination=arguments.destination,
        dry_run=arguments.dry_run,
    )


def create(
    arguments: argparse.Namespace,
    directory: pathlib.Path,
    release_json_file: pathlib.Path,
) -> Any:
    from consortium.cli.operations import scaffolding

    default_compat = scaffolding.default_compatible_framework_version(
        release_json_file=release_json_file
    )
    if arguments.interactive:
        from consortium.cli.ui import widgets

        widgets.require_interactive_tty(
            direct_command_hint="Pass extension create <type> <name> without --interactive."
        )
        if arguments.type is None:
            arguments.type = widgets.select_one(
                message="Extension type", options=[(kind, kind) for kind in TYPES]
            )
            if arguments.type is None:
                return None
        if arguments.name is None:
            arguments.name = widgets.prompt_text(message="Extension name")
            if arguments.name is None:
                return None
        for field, prompt, default in (
            ("label", "Label", ""),
            ("description", "Description", ""),
            ("version", "Version", "0.1.0"),
            (
                "compatible_framework_version",
                "Compatible framework version",
                default_compat,
            ),
        ):
            if getattr(arguments, field) is None:
                value = widgets.prompt_text(message=prompt, default=default)
                if value is None:
                    return None
                setattr(arguments, field, value or None)
        if not arguments.author:
            raw_authors = widgets.prompt_text(
                message="Authors (comma-separated, optional)", default=""
            )
            if raw_authors is None:
                return None
            arguments.author = [
                item.strip() for item in raw_authors.split(",") if item.strip()
            ]
        if not arguments.dependency:
            raw_deps = widgets.prompt_text(
                message="Python dependencies (comma-separated, optional)", default=""
            )
            if raw_deps is None:
                return None
            arguments.dependency = [
                item.strip() for item in raw_deps.split(",") if item.strip()
            ]
        if arguments.type == "plugin" and not arguments.autostart:
            autostart = widgets.confirm(
                message="Autostart plugin when the server starts?",
                default=False,
                danger=False,
            )
            if autostart is None:
                return None
            arguments.autostart = autostart
        if arguments.type == "event-hook" and not arguments.event_type:
            from consortium.framework.event_hooks import EventType

            selected_events = widgets.select_many(
                message="Event types to subscribe to (optional)",
                options=[(name, name) for name in sorted(EventType.__members__)],
            )
            if selected_events is None:
                return None
            arguments.event_type = selected_events
    if not arguments.type or not arguments.name:
        raise CLIUsageError(
            "create requires <type> and <name>; use --interactive for prompts."
        )
    options = {
        "extensions_directory": directory,
        "extension_type": arguments.type,
        "name": arguments.name,
        "compatible_framework_version": arguments.compatible_framework_version
        or default_compat,
        "label": arguments.label,
        "description": arguments.description or "",
        "version": arguments.version or "0.1.0",
        "authors": arguments.author,
        "dependencies": arguments.dependency,
        "autostart": arguments.autostart,
        "event_types": arguments.event_type,
        "destination_override": arguments.destination,
    }
    if arguments.interactive:
        plan = scaffolding.create_extension(**options, dry_run=True)
        show_plan(result=plan, json_output=arguments.json)
        if (
            widgets.confirm(message="Create these files?", default=True, danger=False)
            is not True
        ):
            return None
    return scaffolding.create_extension(**options, dry_run=arguments.dry_run)


def interactive_install(arguments: argparse.Namespace, directory: pathlib.Path) -> Any:
    from consortium.cli.operations import installation
    from consortium.cli.ui import widgets

    widgets.require_interactive_tty(
        direct_command_hint="Pass extension install <source> without --interactive."
    )
    if arguments.select and arguments.all:
        raise CLIUsageError("Use either --select or --all.")
    if arguments.source is None:
        arguments.source = widgets.prompt_text(message="Extension source")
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
                message="Extensions to install",
                options=[(path, path) for path in projects],
            )
            if not arguments.select:
                return None
        selected = list(dict.fromkeys(arguments.select or list(projects)))
        if arguments.name is not None and len(selected) != 1:
            raise CLIUsageError(
                "--name is only allowed for a single selected extension."
            )
        if arguments.destination is not None and len(selected) != 1:
            raise CLIUsageError(
                "--destination is only allowed for a single selected extension."
            )
        plans = []
        for selection in selected:
            normalized = selection.replace("\\", "/").rstrip("/") or "."
            if normalized not in projects:
                raise CLIUsageError("Unknown --select path: " + selection)
            source_project = installation.read_source_project(
                relative=normalized,
                project=projects[normalized],
                allow_invalid=arguments.allow_invalid,
            )
            name = arguments.name
            if name is None and arguments.destination is None:
                name = widgets.prompt_text(
                    message=f"Destination name for {selection}",
                    default=source_project.folder,
                )
                if name is None:
                    return None
            plans.extend(
                installation.plan_installations(
                    extensions_directory=directory,
                    source_directory=source,
                    selections=[normalized],
                    install_all=False,
                    name=name,
                    allow_invalid=arguments.allow_invalid,
                    destination_override=arguments.destination,
                )
            )
        if len({plan.destination for plan in plans}) != len(plans):
            raise CLIUsageError(
                "Selected extensions have duplicate destinations; choose distinct names."
            )
        show_plan(result=plans, json_output=arguments.json)
        if (
            widgets.confirm(
                message="Install these extensions?", default=True, danger=False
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


def _render_cleared_data(labels: list[str], dry_run: bool) -> None:
    for label in labels:
        print_line(
            ("Dry run: " if dry_run else "") + f"Cleared the data stored by {label}."
        )
    if labels and not dry_run:
        print_note(message=LIVE_SERVER_NOTE)


def render_result(arguments: argparse.Namespace, result: Any) -> None:
    from consortium.cli.operations.installation import outside_category_note

    command = arguments.extension_command
    if command == "list":
        layout = supports_layout()
        rows = []
        for extension in result:
            state = extension_status(extension.enabled, extension.valid)
            kind = extension.extension_type or "unknown"
            if not layout:
                bundle = f"  bundle: {extension.bundle}" if extension.bundle else ""
                print_line(f"{extension.identifier}  {kind}  manifest: {state}{bundle}")
                if extension.error:
                    print_line(f"  {extension.error}")
                continue
            identifier = Text(extension.identifier)
            if extension.bundle:
                identifier.append(f"\nbundle: {extension.bundle}", style="dim not bold")
            if extension.error:
                identifier.append(f"\n{extension.error}", style="red not bold")
            rows.append((identifier, Text(kind), status_text(state)))
        if layout:
            print_listing(
                "Extensions", ("Identifier", "Type", "Manifest"), rows, min_width=48
            )
    elif command == "list-data":
        for label in result:
            print_line(label)
        if not result:
            print_line("No extension has stored data.")
    elif command == "clear-data":
        _render_cleared_data(
            labels=[item.identifier for item in result.successes],
            dry_run=arguments.dry_run,
        )
        for failure in result.failures:
            print_error(message=f"{failure.identifier}: {failure.error}")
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
            print_line(("Dry run: " if arguments.dry_run else "") + message)
        for plan in getattr(result, "plan", []):
            if plan.outside_category:
                print_line(
                    outside_category_note(
                        identifier=plan.identifier,
                        extension_type=plan.extension_type,
                    )
                )
        if command == "uninstall":
            _render_cleared_data(labels=result.cleared_data, dry_run=arguments.dry_run)
            if result.unknown_labels:
                print_note(
                    message="Could not read the label of "
                    f"{', '.join(result.unknown_labels)}, so stored data that may "
                    "belong to it was kept. See `consortium extension list-data`."
                )
        for failure in result.failures:
            print_error(message=f"{failure.identifier}: {failure.error}")
    elif command == "show" and "extensions" in result:
        fields = {
            "Bundle": result["identifier"],
            "Name": result["name"] or "unavailable",
            "Description": result["description"] or "none",
            "Location": result["directory"],
        }
        if result["error"]:
            fields["Validation error"] = result["error"]
        print_fields(fields)
        print_line("Extensions:")
        for extension in result["extensions"]:
            state = extension_status(extension["enabled"], extension["valid"])
            kind = extension["extension_type"] or "unknown"
            print_line(f"  {extension['identifier']}  {kind}  manifest: {state}")
    elif command == "show":
        extension = result["extension"]
        state = extension_status(extension["enabled"], extension["valid"])
        fields = {
            "Identifier": extension["identifier"],
            "Type": extension["extension_type"] or "unknown",
            "Manifest state": state,
            "Entry point": extension["entry_point"] or "unavailable",
            "Location": str(extension["directory"]),
            "Dependencies": ", ".join(extension["dependencies"]) or "none",
        }
        if extension["bundle"]:
            fields["Bundle"] = extension["bundle"]
        if extension["error"]:
            fields["Validation error"] = extension["error"]
        print_fields(fields)
        if "metadata" in result:
            print_line("Metadata:")
            for key, value in result["metadata"].items():
                if isinstance(value, list):
                    formatted = ", ".join(str(item) for item in value) or "none"
                else:
                    formatted = str(value)
                print_line(f"  {key}: {formatted}")
    elif command == "create":
        prefix = "Dry run: would create" if result.dry_run else "Created"
        print_line(f"{prefix} {result.identifier} at {result.destination}.")
        print_line("Files: " + ", ".join(result.files))
        if result.outside_category:
            print_line(
                outside_category_note(
                    identifier=result.identifier, extension_type=arguments.type
                )
            )
    else:
        show_plan(result=result, json_output=False)
