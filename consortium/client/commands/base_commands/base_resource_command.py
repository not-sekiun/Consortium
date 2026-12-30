from __future__ import annotations

import uuid
import zipfile
import zlib
from abc import ABC, abstractmethod
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

from rich.table import Table

from consortium.api.models.repository_models import RepositoryResourceModel
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_size_bytes_as_human_readable_str,
)
from consortium.client.ui.messages import (
    print_error,
    print_info,
    print_success,
    print_warning,
)
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.archive_utils import (
    UnsafeArchiveError,
    extract_zip_archive_to_directory,
    resolve_download_output_path,
)
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)
from consortium.client.utils.commands.repository_resources import (
    download_resource_stream_to_file,
    verify_downloaded_resource_checksum,
)
from consortium.client.utils.commands.resource_ids import resolve_id

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class BaseRepositoryResourceCommand[ResourceT: RepositoryResourceModel](
    BaseConnectedCommand, ABC
):
    group = "Resource Management Commands"
    resource_plural: str
    resource_article: str
    resource_list_extra_column: str
    # The `Literal` of the values the list can be sorted by.
    resource_sort_type: Any
    info_verbose_help: str | None = None
    info_verbose_epilog_line: str | None = None

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        # list sub-command
        parser_list = subparsers.add_parser(
            "list",
            help=f"List all {self.resource_plural} along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} list
                  {self.name} list --search test --sort name --limit 20
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(parser=parser_list, searched_fields="name or description")
        add_sort_arguments(parser=parser_list, sort_type=self.resource_sort_type)
        add_limit_argument(parser=parser_list)

        # info sub-command
        info_epilog = f"""
                Examples:
                  {self.name} info 123e4567-e89b-12d3-a456-426614174000
                  {self.name} info 123e4567  # The start of an ID is enough
        """
        if self.info_verbose_epilog_line:
            info_epilog = f"""
                Examples:
                  {self.name} info 123e4567-e89b-12d3-a456-426614174000
                  {self.name} info 123e4567  # The start of an ID is enough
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
                  {self.name} download 123e4567-e89b-12d3-a456-426614174000 --decompress  # Automatically decompresses the {self.name} if it is {self.resource_article} {self.name} directory.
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
        parser_download.add_argument(
            "--skip-checksum",
            help="Skip MD5 checksum verification after downloading (disabled by default).",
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

        # delete sub-command
        parser_delete = subparsers.add_parser(
            "delete",
            help=f"Delete {self.resource_article} {self.name} by its resource ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  {self.name} delete 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_delete.add_argument(
            "resource_id",
            help=f"The {self.name}'s resource ID.",
            nargs=1,
        )

    @abstractmethod
    def _get_list_method(
        self, rest_api: RestAPI
    ) -> Callable[..., Awaitable[list[ResourceT]]]: ...

    @abstractmethod
    async def _get_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> ResourceT: ...

    @abstractmethod
    async def _update_resource_by_id(
        self,
        rest_api: RestAPI,
        resource_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> ResourceT: ...

    @abstractmethod
    async def _delete_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> None: ...

    @abstractmethod
    def _download_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> AsyncGenerator[bytes]: ...

    @abstractmethod
    def _format_list_extra_column(self, resource: ResourceT) -> str: ...

    def _add_extra_info_rows(self, table: Table, resource: ResourceT) -> None:
        return None

    async def _render_extra_info_tables(
        self, rest_api: RestAPI, resource: ResourceT, parsed_args: Namespace
    ) -> None:
        return None

    def _configure_extra_subparsers(self, subparsers: Any) -> None:
        return None

    async def _handle_extra_sub_command(
        self, sub_command: str, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        raise AssertionError(f"Unknown {self.name} sub-command '{sub_command}'")

    async def _resolve_resource_id(
        self, rest_api: RestAPI, typed_id: str
    ) -> str | None:
        return await resolve_id(
            typed_id=typed_id,
            list_method=self._get_list_method(rest_api),
            id_field="resource_id",
            kind=self.name,
        )

    async def _handle_list_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resources = await self._get_list_method(rest_api)(
            search=parsed_args.search,
            sort=get_sort_value(
                parsed_args=parsed_args, sort_type=self.resource_sort_type
            ),
            limit=parsed_args.limit,
        )

        table = Table(title=self.resource_plural.capitalize(), highlight=True)
        add_id_column(table=table)
        table.add_column("Name")
        table.add_column(self.resource_list_extra_column)
        table.add_column("Type")
        table.add_column("Size")
        table.add_column("Datetime Created")
        for resource in resources:
            size = resource.size
            add_table_row(
                table,
                create_id_cell(
                    resource_id=resource.resource_id, full_id=parsed_args.full_id
                ),
                str(resource.name),
                self._format_list_extra_column(resource),
                "DIRECTORY" if resource.is_directory else "FILE",
                format_size_bytes_as_human_readable_str(size_bytes=size)
                if size is not None
                else "N/A",
                format_datetime_as_human_readable_str(
                    datetime_str=resource.datetime_created,
                    include_elapsed_time=True,
                ),
            )
        console.print(table, "")
        return ContinueSignal()

    async def _handle_info_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = await self._resolve_resource_id(
            rest_api=rest_api, typed_id=parsed_args.resource_id[0]
        )
        if resource_id is None:
            return ContinueSignal()
        resource = await self._get_resource_by_id(rest_api, resource_id)

        size = resource.size
        table = Table(title=f"{self.name.capitalize()} Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "Resource ID", str(resource.resource_id))
        add_table_row(table, "Name", str(resource.name))
        add_table_row(table, "Description", str(resource.description))
        add_table_row(
            table,
            "Size",
            f"{size} B ({format_size_bytes_as_human_readable_str(size_bytes=size)})"
            if size is not None
            else "N/A",
        )
        add_table_row(table, "Exists on Disk", str(resource.exists_on_disk))
        add_table_row(table, "MD5 Checksum", str(resource.md5_checksum))
        add_table_row(
            table,
            "Datetime Created",
            format_datetime_as_human_readable_str(
                datetime_str=resource.datetime_created,
                include_elapsed_time=True,
            ),
        )
        add_table_row(
            table,
            "Datetime Modified",
            format_datetime_as_human_readable_str(
                datetime_str=resource.datetime_modified,
                include_elapsed_time=True,
            )
            if resource.datetime_modified is not None
            else "N/A",
        )
        add_table_row(table, "Type", "DIRECTORY" if resource.is_directory else "FILE")
        self._add_extra_info_rows(table, resource)
        console.print(table, "")

        await self._render_extra_info_tables(
            rest_api=rest_api, resource=resource, parsed_args=parsed_args
        )
        return ContinueSignal()

    async def _handle_download_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = await self._resolve_resource_id(
            rest_api=rest_api, typed_id=parsed_args.resource_id[0]
        )
        if resource_id is None:
            return ContinueSignal()
        resource = await self._get_resource_by_id(rest_api, resource_id)

        should_decompress = resource.is_directory and bool(parsed_args.decompress)
        output_path = resolve_download_output_path(
            resource_name=resource.name,
            resource_id=str(resource.resource_id),
            is_directory=resource.is_directory,
            output_arg=parsed_args.output,
            decompress=should_decompress,
        )

        if output_path.exists() or output_path.is_symlink():
            if output_path.is_dir():
                print_error(
                    f"Cannot download {self.name} to '{output_path}' because a "
                    f"directory already exists at that path"
                )
                return ContinueSignal()
            if not parsed_args.overwrite:
                print_error(
                    f"Cannot download {self.name} to '{output_path}' because a file "
                    f"already exists at that path (use -w/--overwrite to overwrite "
                    f"it)"
                )
                return ContinueSignal()

        download_file_path = (
            output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex}.zip")
            if should_decompress
            else output_path
        )

        try:
            print_info(
                f"Downloading {self.name} {'directory' if resource.is_directory else 'file'} "
                f"'{resource.name}' ({resource.resource_id}) to '{output_path}'..."
            )
            downloaded_md5 = await download_resource_stream_to_file(
                resource_stream=self._download_resource_by_id(rest_api, resource_id),
                output_file_path=download_file_path,
                total_size_bytes=resource.size,
            )
            print_success(f"Finished downloading {self.name}")

            if not parsed_args.skip_checksum:
                result = await verify_downloaded_resource_checksum(
                    output_file_path=download_file_path,
                    expected_md5=resource.md5_checksum,
                    is_directory=resource.is_directory,
                    downloaded_file_md5=downloaded_md5
                    if not resource.is_directory
                    else None,
                )
                if result.skipped_reason is not None:
                    print_warning(
                        f"Skipping MD5 checksum verification for {self.name} "
                        f"'{resource.name}' ({resource.resource_id}): "
                        f"{result.skipped_reason}."
                    )
                elif result.error is not None:
                    if should_decompress:
                        print_warning(
                            f"Could not verify MD5 checksum for {self.name} "
                            f"'{resource.name}' ({resource.resource_id}): "
                            f"{result.error}."
                        )
                    else:
                        print_warning(
                            f"Could not verify MD5 checksum for {self.name} "
                            f"'{resource.name}' ({resource.resource_id}): "
                            f"{result.error}. Keeping downloaded {self.name} at "
                            f"'{output_path}'."
                        )
                elif not result.matched:
                    if should_decompress:
                        print_warning(
                            f"MD5 checksum mismatch for {self.name} '{resource.name}' "
                            f"({resource.resource_id}): expected {result.expected}, "
                            f"got {result.actual}. Proceeding to decompress to "
                            f"'{output_path}'."
                        )
                    else:
                        print_warning(
                            f"MD5 checksum mismatch for {self.name} '{resource.name}' "
                            f"({resource.resource_id}): expected {result.expected}, "
                            f"got {result.actual}. Keeping downloaded {self.name} at "
                            f"'{output_path}'."
                        )
                else:
                    print_success(f"Verified MD5 checksum ({result.actual})")

            if should_decompress:
                print_info(f"Decompressing {self.name} directory to '{output_path}'...")
                try:
                    await extract_zip_archive_to_directory(
                        archive_file_path=download_file_path,
                        output_directory_path=output_path,
                        overwrite_existing_file=parsed_args.overwrite,
                    )
                except (
                    UnsafeArchiveError,
                    zipfile.BadZipFile,
                    zlib.error,
                    RuntimeError,
                    NotImplementedError,
                    OSError,
                ) as exc:
                    print_error(
                        f"Failed to decompress {self.name} '{resource.name}' "
                        f"({resource.resource_id}): {exc}"
                    )
                    return ContinueSignal()
                print_success(f"Finished decompressing {self.name} to '{output_path}'")
        finally:
            if should_decompress:
                download_file_path.unlink(missing_ok=True)

        return ContinueSignal()

    async def _handle_rename_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = await self._resolve_resource_id(
            rest_api=rest_api, typed_id=parsed_args.resource_id[0]
        )
        if resource_id is None:
            return ContinueSignal()
        resource = await self._get_resource_by_id(rest_api, resource_id)
        new_name = parsed_args.name[0]
        await self._update_resource_by_id(
            rest_api=rest_api, resource_id=resource_id, name=new_name
        )
        print_success(
            f"Renamed {self.name} '{resource.name}' ({resource.resource_id}) to "
            f"'{new_name}'",
        )
        return ContinueSignal()

    async def _handle_describe_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = await self._resolve_resource_id(
            rest_api=rest_api, typed_id=parsed_args.resource_id[0]
        )
        if resource_id is None:
            return ContinueSignal()
        resource = await self._get_resource_by_id(rest_api, resource_id)
        new_desc = parsed_args.description[0]
        await self._update_resource_by_id(
            rest_api=rest_api, resource_id=resource_id, description=new_desc
        )
        print_success(
            f"Updated description of {self.name} '{resource.name}' "
            f"({resource.resource_id}) to '{new_desc}'",
        )
        return ContinueSignal()

    async def _handle_delete_sub_command(
        self, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        resource_id = await self._resolve_resource_id(
            rest_api=rest_api, typed_id=parsed_args.resource_id[0]
        )
        if resource_id is None:
            return ContinueSignal()
        await self._delete_resource_by_id(rest_api, resource_id)
        print_success(f"Deleted {self.name} '{resource_id}'")
        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args, context=context
                )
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
            case "delete":
                return await self._handle_delete_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case _:
                return await self._handle_extra_sub_command(
                    parsed_args.sub_command, parsed_args, context
                )
