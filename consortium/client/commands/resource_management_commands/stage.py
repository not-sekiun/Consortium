from __future__ import annotations

import json
import os
import pathlib
import tempfile
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from typing import Any

from prompt_toolkit.completion import PathCompleter
from pydantic import JsonValue
from rich.table import Table
from rich.text import Text

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.enums import StageSourceType
from consortium.api.models.stage_models import StageModel, StageSort
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_dict_as_multi_line_key_value_string,
    format_list_as_multi_line_bulleted_string,
    format_stage_status_string_with_color,
)
from consortium.client.ui.messages import (
    print_error,
    print_info,
    print_success,
    print_warning,
)
from consortium.client.ui.tables import (
    add_id_column,
    add_table_row,
    create_id_cell,
    shorten_id,
)
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
    positive_int,
)
from consortium.client.utils.commands.repository_resources import (
    archive_directory_to_file,
    report_resource_upload_progress,
)
from consortium.client.utils.commands.resource_ids import (
    resolve_id,
    resolve_listener_id,
)
from consortium.client.utils.environment_utils import (
    print_containerized_missing_path_notice,
)

_SOURCE_TYPE_CHOICES = tuple(source_type.value for source_type in StageSourceType)


def _parse_stage_data(raw_stage_data: str | None) -> dict[str, JsonValue] | None:
    if raw_stage_data is None:
        return None
    try:
        parsed = json.loads(raw_stage_data)
        # `loads` accepts NaN and infinity, which the server refuses.
        json.dumps(parsed, allow_nan=False)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON for --stage-data: {exc}") from None
    if not isinstance(parsed, dict):
        raise ValueError("--stage-data must be a JSON object.")
    return parsed


def _colored_stage_status(status: str) -> Text:
    return Text.from_markup(
        format_stage_status_string_with_color(status_str=status),
        emoji=False,
    )


def _format_stage_created_message(stage: StageModel) -> str:
    message = f"Created stage '{stage.name}' ({stage.stage_id})"
    if stage.key is not None:
        message += f" with key '{stage.key}'"
    return message


class StageCommand(BaseConnectedCommand):
    name = "stage"
    group = "Resource Management Commands"
    description = "Manage hosted stages through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          stage list
          stage info 123e4567-e89b-12d3-a456-426614174000
          stage create payload 123e4567-e89b-12d3-a456-426614174000 -k win-x64 -m 1
          stage upload ./beacon.exe -k beacon -m 5
          stage update 123e4567-e89b-12d3-a456-426614174000 --disable
          stage delete 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            stage update --help
        """,
    )
    autocompletes = {
        "list": None,
        "info": Autocomplete.STAGE_ID,
        "create": {
            "payload": Autocomplete.PAYLOAD_ID,
            "asset": Autocomplete.ASSET_ID,
        },
        "upload": PathCompleter(),
        "update": Autocomplete.STAGE_ID,
        "delete": Autocomplete.STAGE_ID,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List all hosted stages along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  stage list
                  stage list --full-id
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(
            parser=parser_list, searched_fields="name, description or key"
        )
        add_sort_arguments(parser=parser_list, sort_type=StageSort)
        add_limit_argument(parser=parser_list)

        parser_info = subparsers.add_parser(
            "info",
            help="Display information about a hosted stage by its stage ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  stage info 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_info.add_argument(
            "stage_id",
            help="The stage's ID.",
        )

        parser_create = subparsers.add_parser(
            "create",
            help="Create a hosted stage backed by an existing payload or asset.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  stage create payload 123e4567-e89b-12d3-a456-426614174000
                  stage create asset 123e4567-e89b-12d3-a456-426614174000 -k tools/helper.bin -m 3
                  stage create payload 123e4567-e89b-12d3-a456-426614174000 -l 223e4567-e89b-12d3-a456-426614174000 --disabled
                """,
            ),
        )
        parser_create.add_argument(
            "source_type",
            type=str.upper,
            choices=_SOURCE_TYPE_CHOICES,
            help="Backing repository type: 'payload' or 'asset' (case-insensitive).",
        )
        parser_create.add_argument(
            "resource_id",
            help="UUID of the backing payload or asset.",
        )
        parser_create.add_argument(
            "-k",
            "--key",
            help="Optional unique opaque key for addressing this stage.",
            default=None,
        )
        parser_create.add_argument(
            "-n",
            "--name",
            help="Display name for the stage (the server generates one if omitted).",
            default=None,
        )
        parser_create.add_argument(
            "-d",
            "--description",
            help="Description for the stage.",
            default="",
        )
        parser_create.add_argument(
            "-l",
            "--allowed-listener-id",
            dest="allowed_listener_ids",
            help=(
                "Listener ID permitted to serve this stage; repeat for more. "
                "Omit to allow any staging-enabled listener."
            ),
            action="append",
            default=None,
        )
        parser_create.add_argument(
            "-m",
            "--max-downloads",
            type=positive_int,
            help="Maximum number of deliveries before the stage becomes EXHAUSTED.",
            default=None,
        )
        parser_create.add_argument(
            "--disabled",
            help="Create the stage in the disabled state.",
            action="store_true",
        )
        parser_create.add_argument(
            "--stage-data",
            help="Optional free-form JSON object of stage metadata.",
            default=None,
        )

        parser_upload = subparsers.add_parser(
            "upload",
            help=(
                "Upload a local file or directory as an asset and immediately "
                "register it as a hosted stage."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  stage upload ./beacon.exe
                  stage upload ./beacon.exe -k win-x64 -m 1 -d "one-shot stage"
                  stage upload ./bundle_dir -n bundle -l 223e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_upload.add_argument(
            "asset_path",
            help="Relative or absolute path to the file or directory to upload and stage.",
        )
        parser_upload.add_argument(
            "-k",
            "--key",
            help="Optional unique opaque key for addressing this stage.",
            default=None,
        )
        parser_upload.add_argument(
            "-n",
            "--name",
            help=(
                "Name to give the uploaded asset and stage (defaults to the file or "
                "directory name)."
            ),
            default=None,
        )
        parser_upload.add_argument(
            "-d",
            "--description",
            help="Description for the uploaded asset and stage.",
            default="",
        )
        parser_upload.add_argument(
            "-l",
            "--allowed-listener-id",
            dest="allowed_listener_ids",
            help=(
                "Listener ID permitted to serve this stage; repeat for more. "
                "Omit to allow any staging-enabled listener."
            ),
            action="append",
            default=None,
        )
        parser_upload.add_argument(
            "-m",
            "--max-downloads",
            type=positive_int,
            help="Maximum number of deliveries before the stage becomes EXHAUSTED.",
            default=None,
        )
        parser_upload.add_argument(
            "--disabled",
            help="Create the stage in the disabled state.",
            action="store_true",
        )
        parser_upload.add_argument(
            "--stage-data",
            help="Optional free-form JSON object of stage metadata.",
            default=None,
        )

        parser_update = subparsers.add_parser(
            "update",
            help="Update a hosted stage's configuration.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  stage update 123e4567-e89b-12d3-a456-426614174000 -n "New name" -k new-key
                  stage update 123e4567-e89b-12d3-a456-426614174000 --clear-key --clear-max-downloads
                  stage update 123e4567-e89b-12d3-a456-426614174000 --disable
                  stage update 123e4567-e89b-12d3-a456-426614174000 --reset-download-count --enable
                """,
            ),
        )
        parser_update.add_argument(
            "stage_id",
            help="The ID of the stage to update.",
        )
        parser_update.add_argument(
            "-n",
            "--name",
            help="New display name for the stage.",
            default=None,
        )
        parser_update.add_argument(
            "-d",
            "--description",
            help="New description for the stage.",
            default=None,
        )
        key_group = parser_update.add_mutually_exclusive_group()
        key_group.add_argument(
            "-k",
            "--key",
            help="New unique opaque key for the stage.",
            default=None,
        )
        key_group.add_argument(
            "--clear-key",
            help="Remove the stage's opaque key.",
            action="store_true",
        )
        listeners_group = parser_update.add_mutually_exclusive_group()
        listeners_group.add_argument(
            "-l",
            "--allowed-listener-id",
            dest="allowed_listener_ids",
            help="Replace the allowed listener IDs; repeat for more.",
            action="append",
            default=None,
        )
        listeners_group.add_argument(
            "--clear-allowed-listeners",
            help="Allow any staging-enabled listener to serve this stage.",
            action="store_true",
        )
        max_downloads_group = parser_update.add_mutually_exclusive_group()
        max_downloads_group.add_argument(
            "-m",
            "--max-downloads",
            type=positive_int,
            help="Set a new positive delivery cap.",
            default=None,
        )
        max_downloads_group.add_argument(
            "--clear-max-downloads",
            help="Remove the delivery cap (unlimited deliveries).",
            action="store_true",
        )
        enabled_group = parser_update.add_mutually_exclusive_group()
        enabled_group.add_argument(
            "--enable",
            help="Enable the stage.",
            action="store_true",
        )
        enabled_group.add_argument(
            "--disable",
            help="Disable the stage.",
            action="store_true",
        )
        parser_update.add_argument(
            "--reset-download-count",
            help="Reset the stage's download counter to 0.",
            action="store_true",
        )
        parser_update.add_argument(
            "--stage-data",
            help="Replacement JSON object of stage metadata.",
            default=None,
        )

        parser_delete = subparsers.add_parser(
            "delete",
            help="Delete a hosted stage by its stage ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  stage delete 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_delete.add_argument(
            "stage_id",
            help="The ID of the stage to delete.",
        )

    @staticmethod
    async def _handle_list_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        stages = await context.client_session.rest_api.get_all_stages(
            search=parsed_args.search,
            sort=get_sort_value(parsed_args=parsed_args, sort_type=StageSort),
            limit=parsed_args.limit,
        )

        table = Table(title="Stages", highlight=True)
        add_id_column(table=table)
        table.add_column("Name")
        table.add_column("Key")
        table.add_column("Source")
        table.add_column("Status")
        table.add_column("Downloads")
        table.add_column("Datetime Created")
        for stage in stages:
            resource_id_str = (
                str(stage.resource_id)
                if parsed_args.full_id
                else shorten_id(stage.resource_id)
            )
            downloads = (
                f"{stage.download_count}/{stage.max_downloads}"
                if stage.max_downloads is not None
                else str(stage.download_count)
            )
            add_table_row(
                table,
                create_id_cell(resource_id=stage.stage_id, full_id=parsed_args.full_id),
                stage.name,
                stage.key if stage.key is not None else "-",
                f"{stage.source_type} ({resource_id_str})",
                _colored_stage_status(status=str(stage.status)),
                downloads,
                format_datetime_as_human_readable_str(
                    datetime_str=stage.datetime_created,
                    include_elapsed_time=True,
                ),
            )
        console.print(table, "")
        return ContinueSignal()

    @staticmethod
    async def _handle_info_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        stage = await context.client_session.rest_api.get_stage(
            stage_id=parsed_args.stage_id,
        )

        downloads = (
            f"{stage.download_count} / {stage.max_downloads}"
            if stage.max_downloads is not None
            else f"{stage.download_count} / unlimited"
        )
        allowed_listeners = (
            format_list_as_multi_line_bulleted_string(
                input_list=[
                    str(listener_id) for listener_id in stage.allowed_listener_ids
                ],
            )
            if stage.allowed_listener_ids is not None
            else "Any"
        )
        last_served = (
            format_datetime_as_human_readable_str(
                datetime_str=stage.datetime_last_served,
                include_elapsed_time=True,
            )
            if stage.datetime_last_served is not None
            else "Never"
        )
        stage_data = (
            format_dict_as_multi_line_key_value_string(input_dict=stage.stage_data)
            if stage.stage_data
            else "-"
        )

        table = Table(title="Stage Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "Stage ID", str(stage.stage_id))
        add_table_row(table, "Name", stage.name)
        add_table_row(table, "Description", stage.description or "-")
        add_table_row(table, "Key", stage.key if stage.key is not None else "-")
        add_table_row(table, "Source Type", str(stage.source_type))
        add_table_row(table, "Resource ID", str(stage.resource_id))
        add_table_row(table, "Status", _colored_stage_status(status=str(stage.status)))
        add_table_row(table, "Enabled", str(stage.enabled))
        add_table_row(table, "Downloads", downloads)
        add_table_row(table, "Allowed Listeners", allowed_listeners)
        add_table_row(
            table,
            "Datetime Created",
            format_datetime_as_human_readable_str(
                datetime_str=stage.datetime_created,
                include_elapsed_time=True,
            ),
        )
        add_table_row(table, "Datetime Last Served", last_served)
        add_table_row(table, "Stage Data", stage_data)
        console.print(table, "")
        return ContinueSignal()

    @staticmethod
    async def _handle_create_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        try:
            stage_data = _parse_stage_data(raw_stage_data=parsed_args.stage_data)
        except ValueError as exc:
            print_error(str(exc))
            return ContinueSignal()

        stage = await context.client_session.rest_api.create_stage(
            source_type=StageSourceType(parsed_args.source_type),
            resource_id=parsed_args.resource_id,
            key=parsed_args.key,
            name=parsed_args.name,
            description=parsed_args.description,
            allowed_listener_ids=parsed_args.allowed_listener_ids,
            max_downloads=parsed_args.max_downloads,
            enabled=not parsed_args.disabled,
            stage_data=stage_data,
        )
        print_success(_format_stage_created_message(stage=stage))
        return ContinueSignal()

    @staticmethod
    async def _handle_upload_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        try:
            stage_data = _parse_stage_data(raw_stage_data=parsed_args.stage_data)
        except ValueError as exc:
            print_error(str(exc))
            return ContinueSignal()

        asset_path = pathlib.Path(parsed_args.asset_path)
        if not asset_path.exists():
            print_error(f"Asset path not found: '{asset_path}'")
            print_containerized_missing_path_notice(path=asset_path)
            return ContinueSignal()

        rest_api = context.client_session.rest_api
        # The absolute path, because `.` and `..` have no name of their own.
        resource_name = (
            parsed_args.name
            if parsed_args.name
            else os.path.basename(os.path.abspath(asset_path))
        )
        if asset_path.is_dir():
            print_info(f"Uploading asset directory: '{asset_path}'")
            with tempfile.TemporaryDirectory() as temp_dir_path:
                temp_archive_file_path = pathlib.Path(temp_dir_path, "archive.zip")
                await archive_directory_to_file(
                    directory_path=asset_path,
                    output_archive_file_path=temp_archive_file_path,
                )
                with temp_archive_file_path.open("rb") as asset_file:
                    with report_resource_upload_progress(
                        file_object=asset_file,
                        total_size_bytes=temp_archive_file_path.stat().st_size,
                    ) as upload_file_object:
                        asset = await rest_api.upload_asset(
                            file_object=upload_file_object,
                            is_directory=True,
                            name=resource_name,
                            description=parsed_args.description,
                            asset_directory_archive_file_format=".zip",
                        )
            print_success(
                f"Uploaded asset directory '{asset_path}' as: "
                f"'{asset.name}' ({asset.resource_id})"
            )
        else:
            print_info(f"Uploading asset file: '{asset_path}'")
            with asset_path.open("rb") as asset_file:
                with report_resource_upload_progress(
                    file_object=asset_file,
                    total_size_bytes=asset_path.stat().st_size,
                ) as upload_file_object:
                    asset = await rest_api.upload_asset(
                        file_object=upload_file_object,
                        is_directory=False,
                        name=resource_name,
                        description=parsed_args.description,
                    )
            print_success(
                f"Uploaded asset file '{asset_path}' as: "
                f"'{asset.name}' ({asset.resource_id})"
            )

        try:
            stage = await rest_api.create_stage(
                source_type=StageSourceType.ASSET,
                resource_id=asset.resource_id,
                key=parsed_args.key,
                name=resource_name,
                description=parsed_args.description,
                allowed_listener_ids=parsed_args.allowed_listener_ids,
                max_downloads=parsed_args.max_downloads,
                enabled=not parsed_args.disabled,
                stage_data=stage_data,
            )
        except RestAPIOperationError:
            print_warning(
                "The asset was uploaded but not staged. Stage it with "
                f"`stage create asset {asset.resource_id}`, or remove it with "
                f"`asset delete {asset.resource_id}`."
            )
            raise
        print_success(_format_stage_created_message(stage=stage))
        return ContinueSignal()

    @staticmethod
    async def _handle_update_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        enabled: bool | None = None
        if parsed_args.enable:
            enabled = True
        elif parsed_args.disable:
            enabled = False

        nullable_updates: dict[str, Any] = {}
        if parsed_args.clear_key:
            nullable_updates["key"] = None
        elif parsed_args.key is not None:
            nullable_updates["key"] = parsed_args.key
        if parsed_args.clear_allowed_listeners:
            nullable_updates["allowed_listener_ids"] = None
        elif parsed_args.allowed_listener_ids is not None:
            nullable_updates["allowed_listener_ids"] = parsed_args.allowed_listener_ids
        if parsed_args.clear_max_downloads:
            nullable_updates["max_downloads"] = None
        elif parsed_args.max_downloads is not None:
            nullable_updates["max_downloads"] = parsed_args.max_downloads

        if (
            parsed_args.name is None
            and parsed_args.description is None
            and not nullable_updates
            and enabled is None
            and not parsed_args.reset_download_count
            and parsed_args.stage_data is None
        ):
            print_error(
                "At least one field to update must be specified (--name, "
                "--description, --key, --clear-key, --allowed-listener-id, "
                "--clear-allowed-listeners, --max-downloads, --clear-max-downloads, "
                "--enable, --disable, --reset-download-count, or --stage-data)."
            )
            return ContinueSignal()

        try:
            stage_data = _parse_stage_data(raw_stage_data=parsed_args.stage_data)
        except ValueError as exc:
            print_error(str(exc))
            return ContinueSignal()

        stage = await context.client_session.rest_api.update_stage(
            stage_id=parsed_args.stage_id,
            name=parsed_args.name,
            description=parsed_args.description,
            **nullable_updates,
            enabled=enabled,
            reset_download_count=parsed_args.reset_download_count,
            stage_data=stage_data,
        )
        print_success(f"Updated stage '{stage.name}' ({stage.stage_id})")
        return ContinueSignal()

    @staticmethod
    async def _handle_delete_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        await context.client_session.rest_api.delete_stage(
            stage_id=parsed_args.stage_id,
        )
        print_success(f"Deleted stage '{parsed_args.stage_id}'")
        return ContinueSignal()

    # Puts the whole ID in the place of every typed one, before anything is changed.
    # False once the reason one could not be was printed.
    @staticmethod
    async def _resolve_ids(parsed_args: Namespace, context: ConnectedContext) -> bool:
        rest_api = context.client_session.rest_api

        if parsed_args.sub_command in ("info", "update", "delete"):
            stage_id = await resolve_id(
                typed_id=parsed_args.stage_id,
                list_method=rest_api.get_all_stages,
                id_field="stage_id",
                kind="stage",
            )
            if stage_id is None:
                return False
            parsed_args.stage_id = stage_id

        if parsed_args.sub_command == "create":
            resource_id = await resolve_id(
                typed_id=parsed_args.resource_id,
                list_method=rest_api.get_all_payloads
                if parsed_args.source_type == StageSourceType.PAYLOAD.value
                else rest_api.get_all_assets,
                id_field="resource_id",
                kind=parsed_args.source_type.lower(),
            )
            if resource_id is None:
                return False
            parsed_args.resource_id = resource_id

        if (
            parsed_args.sub_command in ("create", "upload", "update")
            and parsed_args.allowed_listener_ids is not None
        ):
            listener_ids = []
            for typed_id in parsed_args.allowed_listener_ids:
                listener_id = await resolve_listener_id(
                    rest_api=rest_api, typed_id=typed_id
                )
                if listener_id is None:
                    return False
                listener_ids.append(listener_id)
            parsed_args.allowed_listener_ids = listener_ids

        return True

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        if not await self._resolve_ids(parsed_args=parsed_args, context=context):
            return ContinueSignal()

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "create":
                return await self._handle_create_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "upload":
                return await self._handle_upload_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "update":
                return await self._handle_update_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "delete":
                return await self._handle_delete_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown stage sub-command '{parsed_args.sub_command}'"
                )
