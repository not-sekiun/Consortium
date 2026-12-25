"""Repository resource tools (payloads, artifacts, assets) for Consortium servers."""

import asyncio
import hashlib
import os
import stat
import tempfile
import threading
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import aclosing
from pathlib import Path
from typing import IO, Annotated, Any, Literal
from uuid import uuid4

from langchain.tools import BaseTool, ToolException, tool
from pydantic import Field, StrictBool

from consortium.api.rest import RestAPI
from consortium.harness.permissions.policy import Classification, Classifier, Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers
from consortium.harness.tools._consortium_helpers import (
    ServerArgument,
    build_patch_payload,
    error_json,
    is_valid_uuid,
    run_api,
    server_phrase,
    summarize_artifact,
    summarize_asset,
    summarize_payload,
)
from consortium.harness.tools.file_tools import Workspace

type ResourceKind = Literal["payload", "artifact", "asset"]
type ArchiveFormat = Literal[".zip", ".tar", ".tar.gz", ".tar.bz2", ".tar.xz"]

_VALID_RESOURCES = frozenset({"payload", "artifact", "asset"})
_DOWNLOAD_CHUNK_SIZE = 65_536
_MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024
_TRANSFER_TIMEOUT_SECONDS = 600
_MAX_SKIPPED_REPORTED = 50

ResourceArgument = Annotated[
    ResourceKind,
    Field(
        description=(
            "Repository resource type: 'payload' (built by an agent generator), "
            "'artifact' (collected from an agent), or 'asset' (uploaded by an operator)."
        )
    ),
]

DownloadPathArgument = Annotated[
    str,
    Field(
        description=(
            "Destination file path inside the workspace. Directory resources are "
            "streamed by the server as a ZIP archive."
        )
    ),
]


def _classify_resource_call(
    level: Risk,
    describe: Callable[[str | None, str, str], str],
    *,
    require_id: bool = True,
) -> Classifier:
    def classify(args: Mapping[str, Any]) -> Classification:
        resource = args.get("resource")
        if not isinstance(resource, str) or resource not in _VALID_RESOURCES:
            return Classification(
                Risk.FORBIDDEN,
                "'resource' must be 'payload', 'artifact', or 'asset'.",
            )
        raw_id = ""
        if require_id:
            candidate = args.get("resource_id")
            if not is_valid_uuid(candidate):
                return Classification(
                    Risk.FORBIDDEN, "'resource_id' must be a valid UUID."
                )
            raw_id = candidate
        server = args.get("server")
        server_name = server if isinstance(server, str) else None
        return Classification(level, describe(server_name, resource, raw_id))

    return classify


def build_repository_tools(
    servers: Servers, workspace: Workspace | None = None
) -> list[BaseTool]:
    """Return tools for inspecting, updating, deleting, and transferring repository resources.

    Download and upload tools are included only when `workspace` is configured, and
    enforce the same workspace confinement and path safeguards as the local file tools.
    """

    @risk(
        _classify_resource_call(
            Risk.SAFE,
            lambda s, kind, _rid: f"It lists {kind}s{server_phrase(s)}.",
            require_id=False,
        )
    )
    @tool
    async def list_resources(server: ServerArgument, resource: ResourceArgument) -> str:
        """List repository resources of a given type on the server (compact summaries)."""
        if resource not in _VALID_RESOURCES:
            return error_json("'resource' must be 'payload', 'artifact', or 'asset'.")

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            if resource == "payload":
                return [
                    summarize_payload(payload=item)
                    for item in await rest_api.get_all_payloads()
                ]
            if resource == "artifact":
                return [
                    summarize_artifact(artifact=item)
                    for item in await rest_api.get_all_artifacts()
                ]
            return [
                summarize_asset(asset=item) for item in await rest_api.get_all_assets()
            ]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        _classify_resource_call(
            Risk.SAFE,
            lambda s, kind, rid: f"It reads {kind} '{rid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_resource(
        server: ServerArgument, resource: ResourceArgument, resource_id: str
    ) -> str:
        """Return full metadata for one payload, artifact, or asset stored on the server."""
        if resource not in _VALID_RESOURCES:
            return error_json("'resource' must be 'payload', 'artifact', or 'asset'.")

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            if resource == "payload":
                item = await rest_api.get_payload_by_resource_id(
                    resource_id=resource_id
                )
            elif resource == "artifact":
                item = await rest_api.get_artifact_by_resource_id(
                    resource_id=resource_id
                )
            else:
                item = await rest_api.get_asset_by_resource_id(resource_id=resource_id)
            return item.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"resource_id": resource_id},
        )

    @risk(
        _classify_resource_call(
            Risk.RISKY,
            lambda s, kind, rid: f"It updates {kind} '{rid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def update_resource(
        server: ServerArgument,
        resource: ResourceArgument,
        resource_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Rename or re-describe a payload, artifact, or asset stored on the server."""
        if resource not in _VALID_RESOURCES:
            return error_json("'resource' must be 'payload', 'artifact', or 'asset'.")
        body = build_patch_payload(name=name, description=description)
        if not body:
            return error_json(
                "Provide at least one of 'name' or 'description' to update."
            )

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            if resource == "payload":
                item = await rest_api.update_payload_by_resource_id(
                    resource_id=resource_id, new_payload_attributes=body
                )
            elif resource == "artifact":
                item = await rest_api.update_artifact_by_resource_id(
                    resource_id=resource_id, new_artifact_attributes=body
                )
            else:
                item = await rest_api.update_asset_by_resource_id(
                    resource_id=resource_id, new_asset_attributes=body
                )
            return item.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"resource_id": resource_id},
        )

    @risk(
        _classify_resource_call(
            Risk.RISKY,
            lambda s, kind, rid: (
                f"It permanently deletes {kind} '{rid}'{server_phrase(s)}."
            ),
        )
    )
    @tool
    async def delete_resource(
        server: ServerArgument, resource: ResourceArgument, resource_id: str
    ) -> str:
        """Permanently delete a payload, artifact, or asset from the server's repository."""
        if resource not in _VALID_RESOURCES:
            return error_json("'resource' must be 'payload', 'artifact', or 'asset'.")

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            if resource == "payload":
                await rest_api.delete_payload_by_resource_id(resource_id=resource_id)
            elif resource == "artifact":
                await rest_api.delete_artifact_by_resource_id(resource_id=resource_id)
            else:
                await rest_api.delete_asset_by_resource_id(resource_id=resource_id)
            return {
                "deleted": True,
                "resource": resource,
                "resource_id": resource_id,
            }

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"resource_id": resource_id},
        )

    tools: list[BaseTool] = [
        list_resources,
        get_resource,
        update_resource,
        delete_resource,
    ]

    if workspace is not None:
        tools.extend(_build_transfer_tools(servers=servers, workspace=workspace))

    return tools


def _build_transfer_tools(servers: Servers, workspace: Workspace) -> list[BaseTool]:
    def classify_download(args: Mapping[str, Any]) -> Classification:
        resource = args.get("resource")
        if not isinstance(resource, str) or resource not in _VALID_RESOURCES:
            return Classification(
                Risk.FORBIDDEN,
                "'resource' must be 'payload', 'artifact', or 'asset'.",
            )
        raw_id = args.get("resource_id")
        if not is_valid_uuid(raw_id):
            return Classification(Risk.FORBIDDEN, "'resource_id' must be a valid UUID.")
        result = workspace.classify_write(args)
        if result.risk is Risk.FORBIDDEN:
            return result
        target = workspace.resolve(args["path"])
        verb = "overwrites the existing" if target.exists() else "writes"
        server = args.get("server")
        source = f" from server {server!r}" if isinstance(server, str) else ""
        return Classification(
            Risk.RISKY,
            f"It downloads {resource} '{raw_id}'{source} and {verb} '{target}'.",
        )

    @risk(classify_download)
    @tool
    async def download_resource(
        server: ServerArgument,
        resource: ResourceArgument,
        resource_id: str,
        path: DownloadPathArgument,
    ) -> str:
        """Download a payload, artifact, or asset from the server into the workspace."""
        if resource not in _VALID_RESOURCES:
            return error_json("'resource' must be 'payload', 'artifact', or 'asset'.")

        def _open_stream(rest_api: RestAPI, rid: str) -> AsyncGenerator[bytes]:
            if resource == "payload":
                return rest_api.download_payload_by_resource_id(
                    resource_id=rid, maximum_chunk_size=_DOWNLOAD_CHUNK_SIZE
                )
            if resource == "artifact":
                return rest_api.download_artifact_by_resource_id(
                    resource_id=rid, maximum_chunk_size=_DOWNLOAD_CHUNK_SIZE
                )
            return rest_api.download_asset_by_resource_id(
                resource_id=rid, maximum_chunk_size=_DOWNLOAD_CHUNK_SIZE
            )

        return await _download_to_workspace(
            servers=servers,
            server=server,
            workspace=workspace,
            resource=resource,
            resource_id=resource_id,
            path=path,
            open_stream=_open_stream,
        )

    @risk(workspace.classify_upload)
    @tool
    async def upload_asset(
        server: ServerArgument,
        path: Annotated[
            str,
            Field(
                description=(
                    "File or directory path inside the workspace to upload. "
                    "A local directory is packed into a ZIP archive and uploaded as "
                    "a directory asset; set is_directory=True to unpack an archive "
                    "file as a directory asset."
                )
            ),
        ],
        name: str = "",
        description: str = "",
        is_directory: StrictBool = False,
        archive_format: ArchiveFormat | None = None,
    ) -> str:
        """Upload a workspace file or directory to the server as a new asset."""
        recheck = workspace.classify_upload({"server": server, "path": path})
        if recheck.risk is Risk.FORBIDDEN:
            return error_json(recheck.reason)
        target = workspace.resolve(path)
        if not target.exists():
            return error_json(f"'{path}' does not exist.")

        if target.is_dir():
            if archive_format is not None and archive_format != ".zip":
                return error_json(
                    "Local directories are packed as '.zip'; omit 'archive_format' "
                    "or pass an archive file instead."
                )
            folder_name = target.name or "archive"
            asset_name = name or folder_name
            with tempfile.TemporaryDirectory() as temp_dir:
                archive_path = Path(temp_dir) / f"{folder_name}.zip"
                cancel = threading.Event()
                pack_task = asyncio.create_task(
                    asyncio.to_thread(
                        workspace.pack_directory, path, archive_path, cancel=cancel
                    )
                )
                # Shield `pack_task` so cancelling this coroutine does not cancel the
                # task before we can signal `cancel` and wait for the worker thread to
                # close the ZIP file (otherwise Windows raises PermissionError during
                # temp-dir cleanup and drops CancelledError).
                try:
                    skipped = await asyncio.shield(pack_task)
                except asyncio.CancelledError:
                    cancel.set()
                    # Keep waiting across repeated Ctrl-C interrupts until the worker
                    # thread closes the ZIP handle before TemporaryDirectory cleans up.
                    while not pack_task.done():
                        try:
                            await asyncio.shield(pack_task)
                        except asyncio.CancelledError:
                            continue
                        except ToolException, OSError:
                            break
                    raise
                except (ToolException, OSError) as exc:
                    return error_json(str(exc))

                async def _upload_packed(rest_api: RestAPI) -> dict[str, Any]:
                    async with asyncio.timeout(_TRANSFER_TIMEOUT_SECONDS):
                        with archive_path.open("rb") as archive_file:
                            asset = await rest_api.upload_asset(
                                file_object=archive_file,
                                is_directory=True,
                                name=asset_name,
                                description=description,
                                asset_directory_archive_file_format=".zip",
                            )
                    result = asset.model_dump(mode="json")
                    if skipped:
                        result["skipped_entries"] = skipped[:_MAX_SKIPPED_REPORTED]
                        if len(skipped) > _MAX_SKIPPED_REPORTED:
                            result["skipped_entries_total"] = len(skipped)
                    return result

                try:
                    return await run_api(
                        servers=servers, server=server, operation=_upload_packed
                    )
                except TimeoutError:
                    return error_json(
                        f"Upload timed out after {_TRANSFER_TIMEOUT_SECONDS} seconds."
                    )
                except OSError as exc:
                    return error_json(str(exc))

        if archive_format is not None and not is_directory:
            return error_json(
                "'archive_format' can only be used when 'is_directory' is True."
            )

        async def _upload_file(rest_api: RestAPI) -> dict[str, Any]:
            async with asyncio.timeout(_TRANSFER_TIMEOUT_SECONDS):
                with workspace.open_for_upload(path) as file_object:
                    asset = await rest_api.upload_asset(
                        file_object=file_object,
                        is_directory=is_directory,
                        name=name,
                        description=description,
                        asset_directory_archive_file_format=(
                            archive_format if is_directory else None
                        ),
                    )
            return asset.model_dump(mode="json")

        try:
            return await run_api(servers=servers, server=server, operation=_upload_file)
        except TimeoutError:
            return error_json(
                f"Upload timed out after {_TRANSFER_TIMEOUT_SECONDS} seconds."
            )
        except (ToolException, OSError) as exc:
            return error_json(str(exc))

    return [download_resource, upload_asset]


async def _download_to_workspace(
    servers: Servers,
    server: str,
    workspace: Workspace,
    resource: ResourceKind,
    resource_id: str,
    path: str,
    open_stream: Callable[[RestAPI, str], AsyncGenerator[bytes]],
) -> str:
    if not is_valid_uuid(resource_id):
        return error_json("'resource_id' must be a valid UUID.")
    initial_check = workspace.classify_write({"path": path})
    if initial_check.risk is Risk.FORBIDDEN:
        return error_json(initial_check.reason)
    target = workspace.resolve(path)
    if target.exists() and not target.is_file():
        return error_json(f"'{path}' is not a file.")

    def _recheck_write() -> Path:
        check = workspace.classify_write({"path": path})
        if check.risk is Risk.FORBIDDEN:
            raise ToolException(check.reason)
        resolved = workspace.resolve(path)
        if resolved.exists() and not resolved.is_file():
            raise ToolException(f"'{path}' is not a file.")
        return resolved

    async def _op(rest_api: RestAPI) -> dict[str, Any]:
        md5_hash = hashlib.md5()
        total_bytes = 0
        temp_path: Path | None = None
        stream = open_stream(rest_api, resource_id)
        try:
            async with asyncio.timeout(_TRANSFER_TIMEOUT_SECONDS):
                async with aclosing(stream):
                    temp_file: IO[bytes] | None = None
                    try:
                        async for chunk in stream:
                            total_bytes += len(chunk)
                            if total_bytes > _MAX_DOWNLOAD_BYTES:
                                raise ToolException(
                                    f"Download exceeded the {_MAX_DOWNLOAD_BYTES} byte limit."
                                )
                            if temp_file is None:
                                checked_target = _recheck_write()
                                checked_target.parent.mkdir(parents=True, exist_ok=True)
                                temp_path = checked_target.with_name(
                                    f".consortium-{uuid4().hex}.partial"
                                )
                                temp_file = temp_path.open("xb")
                            temp_file.write(chunk)
                            md5_hash.update(chunk)
                    finally:
                        if temp_file is not None:
                            temp_file.close()

            final_target = _recheck_write()
            if temp_path is None:
                # Server returned an empty resource with no error.
                final_target.parent.mkdir(parents=True, exist_ok=True)
                temp_path = final_target.with_name(f".consortium-{uuid4().hex}.partial")
                with temp_path.open("xb"):
                    pass
            elif temp_path.parent != final_target.parent:
                raise ToolException(f"'{path}' moved while downloading.")

            if os.name != "nt" and final_target.exists():
                os.chmod(temp_path, stat.S_IMODE(final_target.stat().st_mode))
            os.replace(temp_path, final_target)
        except BaseException:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise

        return {
            "resource": resource,
            "resource_id": resource_id,
            "path": final_target.relative_to(workspace.root).as_posix(),
            "bytes_written": total_bytes,
            "md5_checksum": md5_hash.hexdigest(),
        }

    try:
        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"resource_id": resource_id},
        )
    except TimeoutError:
        return error_json(
            f"Download timed out after {_TRANSFER_TIMEOUT_SECONDS} seconds."
        )
    except (ToolException, OSError) as exc:
        return error_json(str(exc))
