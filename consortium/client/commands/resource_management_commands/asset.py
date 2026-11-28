from __future__ import annotations

import pathlib
import tempfile
from argparse import Namespace, RawDescriptionHelpFormatter
from typing import TYPE_CHECKING, Any

from prompt_toolkit.completion import PathCompleter
from pydantic import JsonValue
from rich.table import Table

from consortium.client.commands.base_commands import BaseRepositoryResourceCommand
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.environment_utils import (
    print_containerized_missing_path_notice,
)
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import (
    print_error,
    print_info,
    print_success,
)
from consortium.client.utils.repository_resource_command_utils import (
    archive_directory_to_file,
    report_resource_upload_progress,
)
from consortium.client.utils.ui_utils import add_table_row

if TYPE_CHECKING:
    from consortium.client.client_rest_api import RestAPI


class AssetCommand(BaseRepositoryResourceCommand):
    name = "asset"
    description = "Manage assets through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          asset list
          asset info 123e4567-e89b-12d3-a456-426614174000
          asset upload relative/path/to/asset_file.txt
          asset download 123e4567-e89b-12d3-a456-426614174000
          asset rename 123e4567-e89b-12d3-a456-426614174000 "New name"
          asset describe 123e4567-e89b-12d3-a456-426614174000 "New description"
          asset remove 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            asset download --help
        """,
    )
    resource_plural = "assets"
    resource_article = "an"
    resource_id_column = "Resource ID"
    resource_list_extra_column = "Uploaded By"
    autocompletes = {
        "list": None,
        "info": Autocomplete.ASSET_ID,
        "upload": PathCompleter(),
        "download": Autocomplete.ASSET_ID,
        "rename": Autocomplete.ASSET_ID,
        "describe": Autocomplete.ASSET_ID,
        "remove": Autocomplete.ASSET_ID,
    }

    def _configure_extra_subparsers(self, subparsers: Any) -> None:
        parser_upload = subparsers.add_parser(
            "upload",
            help="Upload an asset file or directory from its file or directory path.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  asset upload relative/path/to/asset_file.txt
                  asset upload /absolute/path/to/asset_directory
                """,
            ),
        )
        parser_upload.add_argument(
            "asset_path",
            help="Relative or absolute path to the file or directory to upload.",
            nargs=1,
        )
        parser_upload.add_argument(
            "-n",
            "--name",
            help=(
                "Name to give the asset when uploaded (defaults to the file or "
                "directory name)."
            ),
            nargs="?",
        )
        parser_upload.add_argument(
            "-d",
            "--description",
            help="Description for the asset.",
            nargs="?",
            default="",
        )

    async def _get_all_resources(self, rest_api: RestAPI) -> list[dict[str, JsonValue]]:
        return await rest_api.get_all_assets()

    async def _get_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> dict[str, JsonValue]:
        return await rest_api.get_asset_by_resource_id(resource_id=resource_id)

    async def _update_resource_by_id(
        self, rest_api: RestAPI, resource_id: str, attributes: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        return await rest_api.update_asset_by_resource_id(
            resource_id=resource_id, new_asset_attributes=attributes
        )

    async def _delete_resource_by_id(self, rest_api: RestAPI, resource_id: str) -> None:
        await rest_api.delete_asset_by_resource_id(resource_id=resource_id)

    def _download_resource_by_id(self, rest_api: RestAPI, resource_id: str):
        return rest_api.download_asset_by_resource_id(resource_id=resource_id)

    def _format_list_extra_column(self, resource: dict[str, JsonValue]) -> str:
        user_account = (resource["data"] or {}).get("user_account")
        resolved_user_account = (resource["data"] or {}).get("resolved_user_account")
        if user_account is None:
            return "N/A"
        elif resolved_user_account is not None:
            return f"{user_account['username']} ({resolved_user_account['user_account_id']})"
        else:
            return f"{user_account['username']} [account no longer exists]"

    def _add_extra_info_rows(
        self, table: Table, resource: dict[str, JsonValue]
    ) -> None:
        data = resource["data"] or {}
        user_account = data.get("user_account")
        resolved_user_account = data.get("resolved_user_account")
        if user_account is None:
            uploaded_by = "N/A"
        elif resolved_user_account is not None:
            uploaded_by = (
                f"{user_account['username']} "
                f"({resolved_user_account['user_account_id']}) "
                f"with role '{user_account['role']}'"
            )
        else:
            uploaded_by = (
                f"{user_account['username']} with role '{user_account['role']}' "
                f"[account no longer exists]"
            )
        add_table_row(table, "Uploaded By", uploaded_by)

    async def _handle_extra_sub_command(
        self, sub_command: str, parsed_args: Namespace, context: ConnectedContext
    ) -> InterpreterSignal:
        if sub_command == "upload":
            rest_api = context.client_session.rest_api
            asset_path = pathlib.Path(parsed_args.asset_path[0])

            if not asset_path.exists():
                print_error(f"Asset path not found: '{asset_path}'")
                print_containerized_missing_path_notice(path=asset_path)
                return ContinueSignal()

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
                                name=(
                                    parsed_args.name
                                    if parsed_args.name
                                    else asset_path.name
                                ),
                                description=parsed_args.description,
                                asset_directory_archive_file_format=".zip",
                            )
                print_success(
                    f"Uploaded asset directory '{asset_path}' as: "
                    f"'{asset['name']}' ({asset['resource_id']})"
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
                            name=parsed_args.name
                            if parsed_args.name
                            else asset_path.name,
                            description=parsed_args.description,
                        )
                print_success(
                    f"Uploaded asset file '{asset_path}' as: "
                    f"'{asset['name']}' ({asset['resource_id']})"
                )

            return ContinueSignal()
        return await super()._handle_extra_sub_command(
            sub_command, parsed_args, context
        )
