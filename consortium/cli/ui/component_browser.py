import argparse
import json
import shlex

from rich.panel import Panel
from rich.text import Text

from consortium.cli.commands import component as command
from consortium.cli.commands.common import CLIArgumentParser, json_value
from consortium.cli.context import CLIContext
from consortium.cli.operations import components
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_OK,
    CLIError,
    print_error,
    stdout_console,
)
from consortium.cli.ui import widgets
from consortium.cli.ui.theme import component_status_badge
from consortium.server.models.component_models import ComponentType


def _tip(arguments: list[str]) -> None:
    print("Tip: " + shlex.join(["consortium", "component", *arguments]))


def _mutate(context: CLIContext, action: str, targets: list[str]) -> None:
    directory = context.paths_service.components_directory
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
        result = components.uninstall_components(
            components_directory=directory, selectors=targets
        )
    else:
        result = components.set_components_enabled(
            components_directory=directory,
            selectors=targets,
            enabled=action == "enable",
        )
    command.render_result(
        arguments=argparse.Namespace(component_command=action, dry_run=False),
        result=result,
    )
    _tip(arguments=[action, *targets, *(["--yes"] if action == "uninstall" else [])])


def _wizard(context: CLIContext, action: str) -> None:
    parser = CLIArgumentParser()
    command.register_parser(subparsers=parser.add_subparsers())
    arguments = parser.parse_args(args=["component", action, "--interactive"])
    result = command.execute(arguments=arguments, context=context)
    if result is None:
        return
    if action == "create":
        print(f"Created {result.identifier} at {result.destination}.")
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
                plan.component_type,
                "--name",
                plan.destination.name,
            ]
            if arguments.ref is not None:
                hint.extend(["--ref", arguments.ref])
            if arguments.allow_invalid:
                hint.append("--allow-invalid")
            _tip(arguments=hint)


def _open_component(context: CLIContext, identifier: str) -> None:
    details = components.get_component_details(
        components_directory=context.paths_service.components_directory,
        selector=identifier,
    )
    item = details.component
    lines = [
        f"Identifier: {item.identifier}",
        f"Type: {item.component_type}",
        f"Manifest enabled: {item.enabled}",
        f"Entry point: {item.entry_point or 'unavailable'}",
        f"Location: {item.directory}",
        "Dependencies: " + (", ".join(item.dependencies) or "none"),
    ]
    if item.error:
        lines.append("Validation error: " + item.error)
    stdout_console.print(Panel(Text("\n".join(lines)), title="Component details"))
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
        fresh = components.get_component_details(
            components_directory=context.paths_service.components_directory,
            selector=identifier,
        )
        metadata = components.load_component_metadata(
            component=fresh.component,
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
            ("create", "Create new component"),
            ("install", "Install component"),
            ("back", "Back"),
        ]
    )
    action = widgets.select_one(message="Component actions", options=options)
    if action in ("enable", "disable", "uninstall"):
        _mutate(context=context, action=action, targets=targets)
    elif action in ("create", "install"):
        _wizard(context=context, action=action)


def run_component_browser(
    context: CLIContext, initial_type: ComponentType | None = None
) -> int:
    widgets.require_interactive_tty(
        direct_command_hint="Use direct commands such as 'consortium component list'."
    )
    state = widgets.BrowserState(category=initial_type)
    while True:
        try:
            discovered = components.discover_components(
                components_directory=context.paths_service.components_directory
            )
        except CLIError as error:
            print_error(message=str(error))
            return error.exit_code
        items = [
            widgets.BrowserItem(
                id=item.identifier,
                label=f"{item.identifier}  {item.component_type}  manifest: "
                + component_status_badge(enabled=bool(item.enabled), valid=item.valid)[
                    1
                ],
                category=item.component_type,
            )
            for item in discovered
        ]
        action, cursor_id = widgets.run_list_browser(
            message="Components", items=items, state=state
        )
        if action == "back":
            return EXIT_OK
        if action == "cancel":
            return EXIT_CANCELLED
        try:
            if action == "open" and cursor_id is not None:
                _open_component(context=context, identifier=cursor_id)
            elif action == "actions":
                visible_ids = {item.id for item in state.filtered_items(items=items)}
                targets = sorted(state.selected_ids & visible_ids) or (
                    [cursor_id] if cursor_id is not None else []
                )
                _actions(context=context, targets=targets)
                state.selected_ids.clear()
        except CLIError as error:
            print_error(message=str(error))
