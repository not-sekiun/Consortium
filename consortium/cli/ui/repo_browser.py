import json
import pathlib
import shlex
from typing import TypedDict

from rich.filesize import decimal
from rich.panel import Panel
from rich.text import Text

from consortium.cli.context import CLIContext
from consortium.cli.operations import repositories
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_ERROR,
    EXIT_OK,
    CLIError,
    CLIOperationError,
    print_error,
    stdout_console,
)
from consortium.cli.ui import widgets
from consortium.cli.ui.theme import repository_status_badge


def _size(size: int | None) -> str:
    return decimal(size=size) if size is not None else "unavailable"


def _key(entry: repositories.RepositoryResourceEntry) -> str:
    return (
        "id:" + entry.resource_id
        if entry.resource_id is not None
        else "untracked:" + entry.relative_path
    )


class _Selector(TypedDict):
    resource_id: str | None
    untracked_path: str | None


def _selector(key: str) -> _Selector:
    kind, value = key.split(":", 1)
    return {
        "resource_id": value if kind == "id" else None,
        "untracked_path": value if kind == "untracked" else None,
    }


def _selector_arguments(key: str) -> list[str]:
    kind, value = key.split(":", 1)
    return [value] if kind == "id" else ["--untracked", value]


def _tip(arguments: list[str]) -> None:
    print("Tip: " + shlex.join(["consortium", "repo", *arguments]))


def _batch_summary(
    result: repositories.BatchResult | repositories.RepositoryClearResult,
) -> None:
    print(f"Deleted {len(result.successes)} entries; {len(result.failures)} failed.")
    for failure in result.failures:
        print_error(message=f"{failure.identifier}: {failure.error}")


def _delete(context: CLIContext, repository: str, targets: list[str]) -> None:
    if (
        widgets.confirm(
            message=f"Delete from {repository}: " + ", ".join(targets) + "?",
            default=False,
            danger=True,
        )
        is not True
    ):
        return
    ids = [key.split(":", 1)[1] for key in targets if key.startswith("id:")]
    paths = [key.split(":", 1)[1] for key in targets if key.startswith("untracked:")]
    # The direct operation accepts either tracked IDs or untracked paths per call.
    for resource_ids, untracked_paths in ((ids, []), ([], paths)):
        if not resource_ids and not untracked_paths:
            continue
        try:
            result = repositories.delete_repository_entries(
                context=context,
                repository=repository,
                resource_ids=resource_ids,
                untracked_paths=untracked_paths,
            )
            _batch_summary(result=result)
            hint = ["delete", repository, *resource_ids]
            for path in untracked_paths:
                hint.extend(["--untracked", path])
            _tip(arguments=[*hint, "--yes"])
        except CLIError as error:
            print_error(message=str(error))


def _open(context: CLIContext, repository: str, key: str) -> None:
    result = repositories.open_repository_entry(
        context=context, repository=repository, **_selector(key=key)
    )
    print(f"Opened a copy at {result.exported_path}")
    _tip(arguments=["open", repository, *_selector_arguments(key=key)])


def _export(context: CLIContext, repository: str, key: str) -> None:
    destination = widgets.prompt_text(message="Destination directory", default=".")
    if destination is None:
        return
    overwrite = False
    try:
        result = repositories.export_repository_entry(
            context=context,
            repository=repository,
            destination_directory=pathlib.Path(destination),
            **_selector(key=key),
        )
    except CLIOperationError as error:
        if not str(error).startswith("Destination already exists:"):
            raise
        if (
            widgets.confirm(message=f"{error} Overwrite?", default=False, danger=True)
            is not True
        ):
            return
        overwrite = True
        result = repositories.export_repository_entry(
            context=context,
            repository=repository,
            destination_directory=pathlib.Path(destination),
            **_selector(key=key),
            overwrite=True,
        )
    print(f"Exported {result.source} to {result.destination}")
    _tip(
        arguments=[
            "export",
            repository,
            *_selector_arguments(key=key),
            "--to",
            destination,
            *(["--overwrite"] if overwrite else []),
        ]
    )


def _clear(context: CLIContext, repository: str, include_untracked: bool) -> None:
    plan = repositories.plan_clear_repository(
        context=context, repository=repository, include_untracked=include_untracked
    )
    if (
        widgets.confirm(
            message=f"Clear {repository}: {len(plan.tracked_ids)} tracked, "
            f"{len(plan.missing_ids)} missing, {len(plan.untracked_paths)} untracked?",
            default=False,
            danger=True,
        )
        is not True
    ):
        return
    result = repositories.clear_repository(
        context=context, repository=repository, include_untracked=include_untracked
    )
    _batch_summary(result=result)
    _tip(
        arguments=[
            "clear",
            repository,
            *(["--include-untracked"] if include_untracked else []),
            "--yes",
        ]
    )


def _entry_options(
    entry: repositories.RepositoryResourceEntry,
) -> list[tuple[str, str]]:
    options = []
    if entry.exists_on_disk:
        options.extend(
            [
                ("open", "Open in default viewer"),
                ("export", "Export to directory"),
            ]
        )
    return options


def _details(context: CLIContext, repository: str, key: str) -> None:
    entry = repositories.show_repository_entry(
        context=context, repository=repository, **_selector(key=key)
    )
    lines = [
        f"ID: {entry.resource_id or 'untracked'}",
        f"Path: {entry.relative_path or entry.resource_id}",
        f"Name: {entry.name}",
        f"Status: {entry.status}",
        f"Type: {'directory' if entry.is_directory else 'file'}",
        f"Size: {_size(size=entry.size)}",
        f"Created: {entry.datetime_created or 'unavailable'}",
        f"Modified: {entry.datetime_modified or 'unavailable'}",
        f"MD5: {entry.md5_checksum or 'unavailable'}",
        f"Description: {entry.description}",
        "Data: " + json.dumps(entry.data, indent=2),
    ]
    stdout_console.print(Panel(Text("\n".join(lines)), title=f"{repository} entry"))
    action = widgets.select_one(
        message=entry.name,
        options=[*_entry_options(entry=entry), ("delete", "Delete"), ("back", "Back")],
    )
    if action == "open":
        _open(context=context, repository=repository, key=key)
    elif action == "export":
        _export(context=context, repository=repository, key=key)
    elif action == "delete":
        _delete(context=context, repository=repository, targets=[key])


def _actions(context: CLIContext, repository: str, targets: list[str]) -> None:
    options = []
    if targets:
        options.append(("delete", "Delete selected"))
    if len(targets) == 1:
        entry = repositories.show_repository_entry(
            context=context,
            repository=repository,
            **_selector(key=targets[0]),
            include_checksum=False,
        )
        options.extend(_entry_options(entry=entry))
    options.extend(
        [
            ("clear", "Clear tracked resources"),
            ("clear-all", "Clear all (including untracked)"),
            ("back", "Back"),
        ]
    )
    action = widgets.select_one(message=f"{repository} actions", options=options)
    if action == "delete":
        _delete(context=context, repository=repository, targets=targets)
    elif action == "open":
        _open(context=context, repository=repository, key=targets[0])
    elif action == "export":
        _export(context=context, repository=repository, key=targets[0])
    elif action in ("clear", "clear-all"):
        _clear(
            context=context,
            repository=repository,
            include_untracked=action == "clear-all",
        )


def _resources(context: CLIContext, repository: str) -> int:
    state = widgets.BrowserState()
    while True:
        try:
            entries = repositories.list_repository_entries(
                context=context, repository=repository
            )
        except CLIOperationError as error:
            print_error(message=f"{repository}: {error}")
            return EXIT_ERROR
        items = [
            widgets.BrowserItem(
                id=_key(entry=entry),
                label=repository_status_badge(
                    tracked=entry.resource_id is not None, exists=entry.exists_on_disk
                )[1]
                + f" {entry.name}  {'dir' if entry.is_directory else 'file'}  {_size(size=entry.size)}",
                category=entry.status,
            )
            for entry in entries
        ]
        action, cursor_id = widgets.run_list_browser(
            message=repository, items=items, state=state
        )
        if action == "back":
            return EXIT_OK
        if action == "cancel":
            return EXIT_CANCELLED
        try:
            if action == "open" and cursor_id is not None:
                _details(context=context, repository=repository, key=cursor_id)
            elif action == "actions":
                visible_ids = {item.id for item in state.filtered_items(items=items)}
                targets = sorted(state.selected_ids & visible_ids) or (
                    [cursor_id] if cursor_id is not None else []
                )
                _actions(context=context, repository=repository, targets=targets)
                state.selected_ids.clear()
        except CLIError as error:
            print_error(message=str(error))


def run_repo_browser(context: CLIContext, repository: str | None = None) -> int:
    widgets.require_interactive_tty(
        direct_command_hint="Use direct commands such as 'consortium repo list'."
    )
    if repository is not None:
        return _resources(context=context, repository=repository)
    while True:
        options = []
        for name in repositories.REPOSITORY_NAMES:
            try:
                entries = repositories.list_repository_entries(
                    context=context, repository=name
                )
                label = (
                    f"{name}: {sum(entry.status == 'tracked' for entry in entries)} tracked, "
                    f"{sum(entry.status == 'missing' for entry in entries)} missing, "
                    f"{sum(entry.status == 'untracked' for entry in entries)} untracked, "
                    + _size(size=sum(entry.size or 0 for entry in entries))
                )
            except CLIOperationError as error:
                print_error(message=f"{name}: {error}")
                label = f"{name}: [error] {error}"
            options.append((name, label))
        options.extend([("refresh", "Refresh"), ("quit", "Quit")])
        choice = widgets.select_one(message="Repositories", options=options)
        if choice is None:
            return EXIT_CANCELLED
        if choice == "quit":
            return EXIT_OK
        if choice == "refresh":
            continue
        result = _resources(context=context, repository=choice)
        if result == EXIT_CANCELLED:
            return result
