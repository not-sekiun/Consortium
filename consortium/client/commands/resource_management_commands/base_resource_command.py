from __future__ import annotations

import pathlib
import shutil
import tempfile
from abc import ABC, abstractmethod
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue
from rich.table import Table

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.utils.formatter_utils import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_size_bytes_as_human_readable_str,
)
from consortium.client.utils.printer_utils import (
    console,
    print_error,
    print_info,
    print_success,
)
from consortium.client.utils.repository_resource_command_utils import (
    download_resource_stream_to_file,
)

if TYPE_CHECKING:
    from consortium.client.client_rest_api import RestAPI


class BaseRepositoryResourceCommand(BaseConnectedCommand, ABC):
    group = "Resource Management Commands"
    resource_plural: str
    resource_article: str
    resource_id_column: str
    resource_list_extra_column: str
    info_verbose_help: str | None = None
    info_verbose_epilog_line: str | None = None

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        # list sub-command
        subparsers.add_parser(
            "list",
            help=f"List all {self.resource_plural} along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} list
                """,
            ),
        )

        # info sub-command
        info_epilog = f"""
                Examples:
                  {self.name} info 123e4567-e89b-12d3-a456-426614174000
        """
        if self.info_verbose_epilog_line:
            info_epilog = f"""
                Examples:
                  {self.name} info 123e4567-e89b-12d3-a456-426614174000
                  {self.name} info 123e4567-e89b-12d3-a456-426614174000 --verbose  # {self.info_verbose_epilog_line}
            """
        parser_info = subparsers.add_parser(
            "info",
            help=f"Display information about {self.resource_article} {self.name} by its resource ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(info_epilog),
        )
        parser_info.add_argument(
            "resource_id",
            help=f"The {self.name}'s resource ID.",
            nargs=1,
        )
        if self.info_verbose_help is not None:
            parser_info.add_argument(
                "-v",
                "--verbose",
                help=self.info_verbose_help,
                action="store_true",
            )

        self._configure_extra_subparsers(subparsers)

        # download sub-command
        parser_download = subparsers.add_parser(
            "download",
            help=f"Download {self.resource_article} {self.name} by its resource ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} download 123e4567-e89b-12d3-a456-426614174000
                  {self.name} download 123e4567-e89b-12d3-a456-426614174000 --decompress  # Automatically decompresses the {self.name} if it is a {self.name} directory.
                """,
            ),
        )
        parser_download.add_argument(
            "resource_id",
            help=f"The {self.name}'s resource ID.",
            nargs=1,
        )
        parser_download.add_argument(
            "-o",
            "--output",
            help=(
                f"Output path to write the {self.name} file or directory to (defaults to "
                f"the current working directory with the {self.name}'s name)."
            ),
            nargs="?",
        )
        parser_download.add_argument(
            "-w",
            "--overwrite",
            help=(
                "Overwrite the output file if it already exists (disabled by default). "
                "Refuses to overwrite if the output path is an existing directory."
            ),
            action="store_true",
        )
        parser_download.add_argument(
            "-d",
            "--decompress",
            help=(
                f"Automatically decompress downloaded archive (.zip) {self.name} directories "
                f"(disabled by default). Does not decompress {self.resource_plural} explicitly marked "
                "as files even if they are zip archives."
            ),
            action="store_true",
        )

        # rename sub-command
        parser_rename = subparsers.add_parser(
            "rename",
            help=f"Set the name of {self.resource_article} {self.name} by its resource ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} rename 123e4567-e89b-12d3-a456-426614174000 "New name"
                """,
            ),
        )
        parser_rename.add_argument(
            "resource_id",
            help=f"The {self.name}'s resource ID.",
            nargs=1,
        )
        parser_rename.add_argument(
            "name",
            help=f"New name for the {self.name}.",
            nargs=1,
        )

        # describe sub-command
        parser_describe = subparsers.add_parser(
            "describe",
            help=f"Set the description of {self.resource_article} {self.name} by its resource ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} describe 123e4567-e89b-12d3-a456-426614174000 "New description"
                """,
            ),
        )
        parser_describe.add_argument(
            "resource_id",
            help=f"The resource ID of the {self.name} whose description should be changed.",
            nargs=1,
        )
        parser_describe.add_argument(
            "description",
            help=f"New description for the {self.name}.",
            nargs=1,
        )

        # remove sub-command
        parser_remove = subparsers.add_parser(
            "remove",
            help=f"Delete {self.resource_article} {self.name} by its resource ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} remove 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_remove.add_argument(
            "resource_id",
            help=f"The {self.name}'s resource ID.",
            nargs=1,
        )

    @abstractmethod
    async def _get_all_resources(
        self, rest_api: RestAPI
    ) -> list[dict[str, JsonValue]]: ...

    @abstractmethod
    async def _get_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> dict[str, JsonValue]: ...

    @abstractmethod
    async def _update_resource_by_id(
        self, rest_api: RestAPI, resource_id: str, attributes: dict[str, JsonValue]
    ) -> dict[str, JsonValue]: ...

    @abstractmethod
    async def _delete_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> None: ...

    @abstractmethod
    def _download_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> AsyncGenerator[bytes]: ...

    @abstractmethod
    def _format_list_extra_column(self, resource: dict[str, JsonValue]) -> str: ...

    def _add_extra_info_rows(
        self, table: Table, resource: dict[str, JsonValue]
    ) -> None:
        return None

    def _render_extra_info_tables(
        self, resource: dict[str, JsonValue], parsed_args: Namespace
    ) -> None:
        return None

    def _configure_extra_subparsers(self, subparsers: Any) -> None:
        return None

    async def _handle_extra_sub_command(
        self, sub_command: str, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        raise AssertionError(f"Unknown {self.name} sub-command '{sub_command}'")

    async def _handle_list_sub_command(
        self, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resources = await self._get_all_resources(rest_api)

        table = Table(title=self.resource_plural.capitalize(), highlight=True)
        table.add_column(self.resource_id_column)
        table.add_column("Name")
        table.add_column(self.resource_list_extra_column)
        table.add_column("Type")
        table.add_column("Size")
        table.add_column("Datetime Created")
        for resource in resources:
            size = resource["size"]
            table.add_row(
                str(resource["resource_id"]),
                str(resource["name"]),
                self._format_list_extra_column(resource),
                "DIRECTORY" if resource["is_directory"] else "FILE",
                format_size_bytes_as_human_readable_str(size_bytes=size)
                if size is not None
                else "N/A",
                format_datetime_as_human_readable_str(
                    datetime_str=str(resource["datetime_created"]),
                    include_elapsed_time=True,
                ),
            )
        console.print(table, "")
        return ContinueSignal()

    async def _handle_info_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = parsed_args.resource_id[0]
        resource = await self._get_resource_by_id(rest_api, resource_id)

        size = resource["size"]
        table = Table(title=f"{self.name.capitalize()} Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        table.add_row("Resource ID", str(resource["resource_id"]))
        table.add_row("Name", str(resource["name"]))
        table.add_row("Description", str(resource["description"]))
        table.add_row(
            "Size",
            f"{size} B ({format_size_bytes_as_human_readable_str(size_bytes=size)})"
            if size is not None
            else "N/A",
        )
        table.add_row("Exists on Disk", str(resource["exists_on_disk"]))
        table.add_row("MD5 Checksum", str(resource["md5_checksum"]))
        table.add_row(
            "Datetime Created",
            format_datetime_as_human_readable_str(
                datetime_str=str(resource["datetime_created"]),
                include_elapsed_time=True,
            ),
        )
        table.add_row(
            "Datetime Modified",
            format_datetime_as_human_readable_str(
                datetime_str=str(resource["datetime_modified"]),
                include_elapsed_time=True,
            ),
        )
        table.add_row("Type", "DIRECTORY" if resource["is_directory"] else "FILE")
        self._add_extra_info_rows(table, resource)
        console.print(table, "")

        self._render_extra_info_tables(resource, parsed_args)
        return ContinueSignal()

    async def _handle_download_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = parsed_args.resource_id[0]
        resource = await self._get_resource_by_id(rest_api, resource_id)

        output_file_path = pathlib.Path(
            parsed_args.output
            if parsed_args.output
            else (
                str(resource["name"])
                if not resource["is_directory"]
                else str(resource["name"]) + ".zip"
            ),
        ).resolve()

        if output_file_path.exists():
            if output_file_path.is_dir():
                print_error(
                    f"Cannot download {self.name} to '{output_file_path}' because a "
                    f"directory already exists at that path"
                )
                return ContinueSignal()
            if not parsed_args.overwrite:
                print_error(
                    f"Cannot download {self.name} to '{output_file_path}' because a file "
                    f"already exists at that path (use -w/--overwrite to overwrite "
                    f"it)"
                )
                return ContinueSignal()

        print_info(
            f"Downloading {self.name} {'directory' if resource['is_directory'] else 'file'} "
            f"'{resource['name']}' ({resource['resource_id']}) to '{output_file_path}'..."
        )
        await download_resource_stream_to_file(
            resource_stream=self._download_resource_by_id(rest_api, resource_id),
            output_file_path=output_file_path,
            total_size_bytes=resource["size"],
        )
        print_success(f"Finished downloading {self.name}")

        if resource["is_directory"] and parsed_args.decompress:
            print_info(f"Decompressing {self.name} directory: '{output_file_path}'")
            with tempfile.TemporaryDirectory() as temp_dir:
                shutil.unpack_archive(output_file_path, temp_dir)
                output_file_path.unlink()
                shutil.move(temp_dir, output_file_path)
            print_success(f"Finished decompressing {self.name}")

        return ContinueSignal()

    async def _handle_rename_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = parsed_args.resource_id[0]
        resource = await self._get_resource_by_id(rest_api, resource_id)
        new_name = parsed_args.name[0]
        await self._update_resource_by_id(rest_api, resource_id, {"name": new_name})
        print_success(
            f"Renamed {self.name} '{resource['name']}' ({resource['resource_id']}) to "
            f"'{new_name}'",
        )
        return ContinueSignal()

    async def _handle_describe_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = parsed_args.resource_id[0]
        resource = await self._get_resource_by_id(rest_api, resource_id)
        new_desc = parsed_args.description[0]
        await self._update_resource_by_id(
            rest_api, resource_id, {"description": new_desc}
        )
        print_success(
            f"Updated description of {self.name} '{resource['name']}' "
            f"({resource['resource_id']}) to '{new_desc}'",
        )
        return ContinueSignal()

    async def _handle_remove_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = parsed_args.resource_id[0]
        await self._delete_resource_by_id(rest_api, resource_id)
        print_success(f"Deleted {self.name} '{resource_id}'")
        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(context=context)
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "download":
                return await self._handle_download_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "rename":
                return await self._handle_rename_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "describe":
                return await self._handle_describe_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "remove":
                return await self._handle_remove_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case _:
                return await self._handle_extra_sub_command(
                    parsed_args.sub_command, parsed_args, context
                )
