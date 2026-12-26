import argparse
import asyncio
import pathlib
import sys
from typing import Any

from rich.filesize import decimal
from rich.text import Text

from consortium.cli.commands.common import (
    CLIArgumentParser,
    add_dry_run_option,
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
    print_error,
    print_fields,
    print_line,
    print_listing,
    status_text,
    supports_layout,
)
from consortium.server.models.repository_models import RepositoryName

SERVER_CONFIG_HELP = (
    "Server configuration file naming the database to use. Defaults to "
    "data/server/server_config.yaml."
)
INDEX_NOTE = (
    "Repository changes are saved to the database immediately, but an already-running "
    "server keeps its in-memory index until restart."
)


def _add_server_config_option(
    parser: argparse.ArgumentParser, group_level: bool = False
) -> None:
    parser.add_argument(
        "-s",
        "--server-config",
        default=None if group_level else argparse.SUPPRESS,
        metavar="PATH",
        help=SERVER_CONFIG_HELP,
    )


def _add_repository_arg(
    parser: argparse.ArgumentParser, optional: bool = False
) -> None:
    parser.add_argument(
        "repository",
        nargs="?" if optional else None,
        choices=[name.value for name in RepositoryName],
    )


def _add_single_selector_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("id", nargs="?")
    parser.add_argument("--untracked")


def _register_browse_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="browse", help="Browse repositories interactively"
    )
    _add_repository_arg(parser=parser, optional=True)
    _add_server_config_option(parser=parser)


def _register_list_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="list", help="Summarize repositories or list entries in one repository"
    )
    _add_repository_arg(parser=parser, optional=True)
    parser.add_argument("--status", choices=("tracked", "missing", "untracked"))
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_show_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="show", help="Show details for one entry")
    _add_repository_arg(parser=parser)
    _add_single_selector_args(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_open_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="open", help="Open a temporary copy of an entry in the default viewer"
    )
    _add_repository_arg(parser=parser)
    _add_single_selector_args(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_export_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="export", help="Export an entry to a directory")
    _add_repository_arg(parser=parser)
    _add_single_selector_args(parser=parser)
    parser.add_argument("--to", required=True, type=pathlib.Path)
    parser.add_argument("--overwrite", action="store_true")
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_delete_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="delete", help="Delete repository entries")
    _add_repository_arg(parser=parser)
    parser.add_argument("ids", nargs="*")
    parser.add_argument("--untracked", action="append", default=[])
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_clear_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="clear", help="Clear tracked resources (and optionally untracked files)"
    )
    _add_repository_arg(parser=parser)
    parser.add_argument("--include-untracked", action="store_true")
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        name="repo",
        help="Manage local repositories. " + INDEX_NOTE,
        description="Manage local assets, artifacts, and payloads. " + INDEX_NOTE,
        epilog=INDEX_NOTE,
    )
    _add_server_config_option(parser=parser, group_level=True)
    parser.set_defaults(handler=handle, repo_parser=parser)
    commands = parser.add_subparsers(
        dest="repo_command", parser_class=CLIArgumentParser
    )

    _register_list_parser(commands=commands)
    _register_browse_parser(commands=commands)
    _register_show_parser(commands=commands)
    _register_open_parser(commands=commands)
    _register_export_parser(commands=commands)
    _register_delete_parser(commands=commands)
    _register_clear_parser(commands=commands)
    add_verbose_option_to_direct_commands(commands=commands)


def handle(arguments: argparse.Namespace) -> int:
    server_config = getattr(arguments, "server_config", None)
    # argparse has already checked the value against `choices`.
    if getattr(arguments, "repository", None) is not None:
        arguments.repository = RepositoryName(arguments.repository)
    if arguments.repo_command in (None, "browse"):
        from consortium.cli.ui import repo_browser

        try:
            return repo_browser.run_repo_browser(
                context_factory=lambda: CLIContext(server_config_path=server_config),
                repository=getattr(arguments, "repository", None),
                server_config=server_config,
            )
        except KeyboardInterrupt:
            return EXIT_CANCELLED
        except CLIError as error:
            print_error(message=str(error))
            return error.exit_code
    try:

        async def _run_direct() -> Any:
            async with CLIContext(
                verbose=arguments.verbose, server_config_path=server_config
            ) as context:
                return await execute(arguments=arguments, context=context)

        result = asyncio.run(_run_direct())
        if result is None:
            if arguments.json:
                emit_json(ok=False, errors=[{"message": "Cancelled."}])
            return EXIT_CANCELLED
        failures = getattr(result, "failures", [])
        if arguments.json:
            emit_json(
                ok=not failures,
                result=json_value(value=result),
                errors=[json_value(value=item) for item in failures],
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


async def execute(arguments: argparse.Namespace, context: CLIContext) -> Any:
    from consortium.cli.operations import repositories

    command = arguments.repo_command
    if command == "list":
        if arguments.repository is None:
            if arguments.status is not None:
                raise CLIUsageError("--status requires a repository.")
            return await repositories.summarize_repositories(context=context)
        return await repositories.list_repository_entries(
            context=context, repository=arguments.repository, status=arguments.status
        )
    if command in ("show", "open", "export"):
        if command == "export":
            return await repositories.export_repository_entry(
                context=context,
                repository=arguments.repository,
                destination_directory=arguments.to,
                resource_id=arguments.id,
                untracked_path=arguments.untracked,
                overwrite=arguments.overwrite,
            )
        operation = (
            repositories.show_repository_entry
            if command == "show"
            else repositories.open_repository_entry
        )
        return await operation(
            context=context,
            repository=arguments.repository,
            resource_id=arguments.id,
            untracked_path=arguments.untracked,
        )
    if command == "delete":
        plan = await repositories.delete_repository_entries(
            context=context,
            repository=arguments.repository,
            resource_ids=arguments.ids,
            untracked_paths=arguments.untracked,
            dry_run=True,
        )
        if arguments.dry_run:
            return plan
        message = (
            "Delete " + ", ".join(item.identifier for item in plan.successes) + "?"
        )
    else:
        plan = await repositories.plan_clear_repository(
            context=context,
            repository=arguments.repository,
            include_untracked=arguments.include_untracked,
        )
        count = (
            len(plan.tracked_ids)
            + len(plan.missing_ids)
            + (len(plan.untracked_paths) if arguments.include_untracked else 0)
        )
        if count == 0:
            return repositories.RepositoryClearResult(
                repository=plan.repository,
                tracked_ids=[],
                missing_ids=[],
                untracked_paths=[],
                include_untracked=plan.include_untracked,
                dry_run=arguments.dry_run,
            )
        message = f"Clear {count} entries from {arguments.repository}?"
    if not arguments.dry_run and not arguments.yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise CLIUsageError(
                "Deletion requires terminal confirmation; pass --yes or --dry-run."
            )
        from consortium.cli.ui import widgets

        if widgets.confirm(message=message, default=False, danger=True) is not True:
            return None
    if command == "delete":
        return await repositories.delete_repository_entries(
            context=context,
            repository=arguments.repository,
            resource_ids=arguments.ids,
            untracked_paths=arguments.untracked,
            dry_run=False,
        )
    return await repositories.clear_repository(
        context=context,
        repository=arguments.repository,
        include_untracked=arguments.include_untracked,
        dry_run=arguments.dry_run,
    )


def _print_list(repository: str | None, result: list[Any]) -> None:
    if not supports_layout():
        for item in result:
            if repository is None:
                print_line(
                    f"{item.repository}: {item.tracked_count} tracked, {item.missing_count} missing, {item.untracked_count} untracked, {item.total_size} bytes"
                )
            else:
                print_line(
                    f"{item.resource_id or item.relative_path}  {item.status}  {item.name}  {item.size if item.size is not None else '?'} bytes"
                )
        if not result:
            print_line("No repository entries.")
        return

    if repository is None:
        print_listing(
            "Repositories",
            ("Repository", "Tracked", "Missing", "Untracked", "Size"),
            [
                (
                    Text(item.repository),
                    Text(str(item.tracked_count)),
                    Text(
                        str(item.missing_count),
                        style="red" if item.missing_count else "dim",
                    ),
                    Text(
                        str(item.untracked_count),
                        style="yellow" if item.untracked_count else "dim",
                    ),
                    Text(decimal(item.total_size)),
                )
                for item in result
            ],
            numeric=("Tracked", "Missing", "Untracked", "Size"),
            min_width=56,
        )
    else:
        print_listing(
            f"Repository / {repository}",
            ("Name", "Status", "Size", "ID or path"),
            [
                (
                    Text(item.name),
                    status_text(item.status),
                    Text(decimal(item.size) if item.size is not None else "-"),
                    Text(item.resource_id or item.relative_path, style="dim"),
                )
                for item in result
            ],
            numeric=("Size",),
            min_width=76,
            id_column="ID or path",
        )


def render_result(arguments: argparse.Namespace, result: Any) -> None:
    if arguments.repo_command == "list":
        _print_list(arguments.repository, result)
    elif hasattr(result, "successes"):
        for item in result.successes:
            print_line(
                ("Dry run: would delete " if arguments.dry_run else "Deleted ")
                + item.identifier
            )
        for item in result.failures:
            print_error(message=f"{item.identifier}: {item.error}")
        print_line(
            f"{len(result.successes)} {'planned' if arguments.dry_run else 'deleted'}, {len(result.failures)} failed."
        )
    elif arguments.repo_command == "export":
        print_line(f"Exported {result.source} to {result.destination}")
    elif arguments.repo_command == "open":
        print_line(f"Opened a copy at {result.exported_path}")
    else:
        fields = {
            "Path" if result.relative_path is not None else "ID": result.relative_path
            or result.resource_id,
            "Type": "directory" if result.is_directory else "file",
            "Size": f"{result.size} bytes"
            if result.size is not None
            else "unavailable",
        }
        if result.description:
            fields["Description"] = result.description
        for label, value in (
            ("Created", result.datetime_created),
            ("Modified", result.datetime_modified),
            ("MD5", result.md5_checksum),
        ):
            if value is not None:
                fields[label] = str(value)
        if result.data:
            import json

            fields["Data"] = json.dumps(result.data)
        print_fields(
            fields, title=f"{result.name} ({result.status}, {result.repository})"
        )
