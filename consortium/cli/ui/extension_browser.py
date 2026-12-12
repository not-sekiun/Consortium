import argparse
import json
import shlex

from rich.panel import Panel
from rich.text import Text

from consortium.cli.commands import extension as command
from consortium.cli.commands.common import CLIArgumentParser, json_value
from consortium.cli.context import CLIContext
from consortium.cli.operations import extensions
from consortium.cli.operations.installation import outside_category_note
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_OK,
    CLIError,
    print_error,
    stdout_console,
)
from consortium.cli.ui import widgets
from consortium.cli.ui.theme import extension_status_badge
from consortium.server.models.extension_models import ExtensionType


def _tip(arguments: list[str]) -> None:
    print("Tip: " + shlex.join(["consortium", "extension", *arguments]))


def _mutate(context: CLIContext, action: str, targets: list[str]) -> None:
    directory = context.paths_service.extensions_directory
    if action == "uninstall":
        if (
            widgets.confirm(
                message="Uninstall " + ", ".join(targets) + "?",
                default=False,
                danger=True,
            )
            is not True
        ):
            return
        result = extensions.uninstall_extensions(
            extensions_directory=directory, selectors=targets
        )
    else:
        result = extensions.set_extensions_enabled(
            extensions_directory=directory,
            selectors=targets,
            enabled=action == "enable",
        )
    command.render_result(
        arguments=argparse.Namespace(extension_command=action, dry_run=False),
        result=result,
    )
    _tip(arguments=[action, *targets, *(["--yes"] if action == "uninstall" else [])])


def _wizard(context: CLIContext, action: str) -> None:
    parser = CLIArgumentParser()
    command.register_parser(subparsers=parser.add_subparsers())
    arguments = parser.parse_args(args=["extension", action, "--interactive"])
    result = command.execute(arguments=arguments, context=context)
    if result is None:
        return
    if action == "create":
        print(f"Created {result.identifier} at {result.destination}.")
        if result.outside_category:
            print(
                outside_category_note(
                    identifier=result.identifier, extension_type=arguments.type
                )
            )
        hint = ["create", arguments.type, arguments.name]
        for option in (
            "label",
            "description",
            "version",
            "compatible_framework_version",
        ):
            value = getattr(arguments, option)
            if value is not None:
                hint.extend(["--" + option.replace("_", "-"), value])
        for author in arguments.author:
            hint.extend(["--author", author])
        for dependency in arguments.dependency:
            hint.extend(["--dependency", dependency])
        if arguments.autostart:
            hint.append("--autostart")
        for event_type in arguments.event_type:
            hint.extend(["--event-type", event_type])
        if arguments.destination is not None:
            hint.extend(["--destination", arguments.destination])
        _tip(arguments=hint)
    else:
        command.render_result(arguments=arguments, result=result)
        for plan in result.plan:
            hint = [
                "install",
                arguments.source,
                "--select",
                plan.source,
                "--type",
                plan.extension_type,
            ]
            if arguments.destination is not None:
                hint.extend(["--destination", arguments.destination])
            else:
                hint.extend(["--name", plan.destination.name])
            if arguments.ref is not None:
                hint.extend(["--ref", arguments.ref])
            if arguments.allow_invalid:
                hint.append("--allow-invalid")
            _tip(arguments=hint)


def _open_extension(context: CLIContext, identifier: str) -> None:
    details = extensions.get_extension_details(
        extensions_directory=context.paths_service.extensions_directory,
        selector=identifier,
    )
    item = details.extension
    lines = [
        f"Identifier: {item.identifier}",
        f"Type: {item.extension_type or 'unknown'}",
        f"Manifest enabled: {item.enabled}",
        f"Entry point: {item.entry_point or 'unavailable'}",
        f"Location: {item.directory}",
        "Dependencies: " + (", ".join(item.dependencies) or "none"),
    ]
    if item.error:
        lines.append("Validation error: " + item.error)
    stdout_console.print(Panel(Text("\n".join(lines)), title="Extension details"))
    options = []
    if item.valid:
        options.extend(
            [
                ("load", "Load class metadata"),
                ("disable", "Disable in manifest")
                if item.enabled
                else ("enable", "Enable in manifest"),
            ]
        )
    options.extend([("uninstall", "Uninstall"), ("back", "Back")])
    action = widgets.select_one(message=item.identifier, options=options)
    if action == "load":
        fresh = extensions.get_extension_details(
            extensions_directory=context.paths_service.extensions_directory,
            selector=identifier,
        )
        metadata = extensions.load_extension_metadata(
            extension=fresh.extension,
            consortium_root=context.paths_service.consortium_root,
        )
        stdout_console.print(
            Panel(
                Text(json.dumps(json_value(value=metadata), indent=2)),
                title="Class metadata",
            )
        )
    elif action in ("enable", "disable", "uninstall"):
        _mutate(context=context, action=action, targets=[identifier])


def _actions(context: CLIContext, targets: list[str]) -> None:
    options = []
    if targets:
        options.extend(
            [
                ("enable", "Enable selected in manifests"),
                ("disable", "Disable selected in manifests"),
                ("uninstall", "Uninstall selected"),
            ]
        )
    options.extend(
        [
            ("create", "Create new extension"),
            ("install", "Install extension"),
            ("back", "Back"),
        ]
    )
    action = widgets.select_one(message="Extension actions", options=options)
    if action in ("enable", "disable", "uninstall"):
        _mutate(context=context, action=action, targets=targets)
    elif action in ("create", "install"):
        _wizard(context=context, action=action)


def run_extension_browser(
    context: CLIContext, initial_type: ExtensionType | None = None
) -> int:
    widgets.require_interactive_tty(
        direct_command_hint="Use direct commands such as 'consortium extension list'."
    )
    state = widgets.BrowserState(category=initial_type)
    while True:
        try:
            discovered = extensions.discover_extensions(
                extensions_directory=context.paths_service.extensions_directory
            )
        except CLIError as error:
            print_error(message=str(error))
            return error.exit_code
        items = [
            widgets.BrowserItem(
                id=item.identifier,
                label=f"{item.identifier}  {item.extension_type or 'unknown'}  manifest: "
                + extension_status_badge(enabled=bool(item.enabled), valid=item.valid)[
                    1
                ],
                category=item.extension_type or "",
            )
            for item in discovered
        ]
        action, cursor_id = widgets.run_list_browser(
            message="Extensions", items=items, state=state
        )
        if action == "back":
            return EXIT_OK
        if action == "cancel":
            return EXIT_CANCELLED
        try:
            if action == "open" and cursor_id is not None:
                _open_extension(context=context, identifier=cursor_id)
            elif action == "actions":
                visible_ids = {item.id for item in state.filtered_items(items=items)}
                targets = sorted(state.selected_ids & visible_ids) or (
                    [cursor_id] if cursor_id is not None else []
                )
                _actions(context=context, targets=targets)
                state.selected_ids.clear()
        except CLIError as error:
            print_error(message=str(error))
