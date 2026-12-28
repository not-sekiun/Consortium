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
    extension_status,
    print_error,
    print_fields,
    print_line,
    stdout_console,
)
from consortium.cli.ui import widgets
from consortium.server.models.extension_models import ExtensionType


def _tip(arguments: list[str]) -> None:
    print_line("Tip: " + shlex.join(["consortium", "extension", *arguments]))


def _mutate(context: CLIContext, action: str, targets: list[str]) -> None:
    directory = context.paths_service.extensions_directory
    if action == "uninstall":
        plan = command.run_async(
            context=context,
            execute=lambda context: extensions.plan_uninstall(
                context=context, selectors=targets, keep_data=False
            ),
        )
        if (
            widgets.confirm(
                message=command.uninstall_prompt(plan=plan),
                default=False,
                danger=True,
            )
            is not True
        ):
            return
        result = command.run_async(
            context=context,
            execute=lambda context: extensions.uninstall(context=context, plan=plan),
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
        print_line(f"Created {result.identifier} at {result.destination}.")
        if result.outside_category:
            print_line(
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
    item = extensions.resolve_extension(
        extensions_directory=context.paths_service.extensions_directory,
        selector=identifier,
    )
    fields = {
        "Identifier": item.identifier,
        "Type": item.extension_type or "unknown",
        "Manifest enabled": str(item.enabled),
        "Entry point": item.entry_point or "unavailable",
        "Location": str(item.directory),
        "Dependencies": ", ".join(item.dependencies) or "none",
    }
    if item.bundle:
        fields["Bundle"] = item.bundle
    if item.error:
        fields["Validation error"] = item.error
    print_fields(fields, title="Extension details")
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
    options.append(("uninstall", "Uninstall"))
    if item.bundle:
        options.append(("uninstall-bundle", "Uninstall whole bundle"))
    options.append(("back", "Back"))
    action = widgets.select_one(message=item.identifier, options=options)
    if action == "load":
        fresh = extensions.resolve_extension(
            extensions_directory=context.paths_service.extensions_directory,
            selector=identifier,
        )
        metadata = extensions.load_extension_metadata(
            extension=fresh,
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
    elif action == "uninstall-bundle" and item.bundle is not None:
        _mutate(context=context, action="uninstall", targets=[item.bundle])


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
                label=item.identifier,
                detail=item.extension_type or "unknown",
                status=extension_status(item.enabled, item.valid),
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
