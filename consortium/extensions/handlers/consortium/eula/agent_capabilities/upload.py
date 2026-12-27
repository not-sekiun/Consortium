import os
import pathlib
import zlib

from consortium.framework.agents import (
    BaseAgentCapability,
    Failure,
    OpSec,
    Success,
    TaskLaunchMessageModel,
)
from consortium.framework.options import SingleValueOption
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityExecutionError,
    AgentCapabilityLaunchError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)

# Target uncompressed bytes the server may send before waiting for an agent ACK,
# converted to a chunk count from `chunk_size` and capped so tiny chunks still stay
# stoppable on cancellation or error.
_ACK_WINDOW_BYTES = 8 * 1024 * 1024
_MAX_ACK_WINDOW_CHUNKS = 64


def _ack_window_for_chunk_size(chunk_size: int) -> int:
    return min(_MAX_ACK_WINDOW_CHUNKS, max(1, _ACK_WINDOW_BYTES // chunk_size))


class UploadCapability(BaseAgentCapability):
    name = "upload"
    description = "Upload a file or directory to the agent"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="source_asset",
            description="The asset ID of the source file or directory to upload.",
            required=True,
            value_type=str,
        ),
        SingleValueOption(
            name="destination",
            description=(
                "Remote path to save the upload. Defaults to current directory using "
                "the asset's file or directory name."
            ),
            required=False,
            value_type=str,
        ),
        SingleValueOption(
            name="recursive",
            description="Upload directory contents recursively. Ignored for files.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="chunk_size",
            description="Chunk size in bytes. Larger values improve speed but use more memory. Chunk size is limited to 8MiB",
            required=False,
            value_type=int,
            default_value=1024 * 1024,
            greater_than_or_equal_to=1,
            less_than_or_equal_to=8 * 1024 * 1024,
        ),
        SingleValueOption(
            name="ignore_empty_dirs",
            description="Skip empty directories during upload.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="compression_level",
            description="Zlib compression level (0-9). Higher values compress more.",
            required=False,
            value_type=int,
            default_value=5,
            greater_than_or_equal_to=0,
            less_than_or_equal_to=9,
        ),
        SingleValueOption(
            name="expand",
            description="Expand environment variables in destination path.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="overwrite",
            description="Overwrite existing files at destination.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
    }
    mitre_attack_techniques = {"T1105"}
    opsec_level = OpSec.MODERATE(
        reason=(
            "Writes uploaded files or directories to disk on the target host, "
            "which may be inspected by AV/EDR file-write monitoring."
        )
    )

    async def on_launch(
        self, task_launch_message: TaskLaunchMessageModel
    ) -> TaskLaunchMessageModel:
        source_asset_id = task_launch_message.arguments["source_asset"]

        try:
            asset = self.services.agent_file_manager_service.get_asset_by_asset_id(
                asset_id=source_asset_id
            )
        except ResourceNotFoundError:
            raise AgentCapabilityLaunchError(
                message=(
                    f"Asset with ID '{source_asset_id}' not found. Hint: Check that "
                    f"the `source_asset` ID is correct and that an asset with that ID "
                    f"exists on the server."
                )
            ) from None

        # Strip server-side-only arguments before sending to agent.
        # Communicate the ACK window so server and agent stay in lockstep.
        task_launch_message.arguments = {
            "destination": task_launch_message.arguments["destination"] or asset.name,
            "expand": task_launch_message.arguments["expand"],
            "overwrite": task_launch_message.arguments["overwrite"],
            "ack_window": _ack_window_for_chunk_size(
                chunk_size=task_launch_message.arguments["chunk_size"]
            ),
        }
        return task_launch_message

    async def on_execute(self) -> Success | Failure | None:
        source_asset_id = self.task_launch_message.arguments["source_asset"]
        recursive = self.task_launch_message.arguments["recursive"]
        chunk_size = self.task_launch_message.arguments["chunk_size"]
        ignore_empty_dirs = self.task_launch_message.arguments["ignore_empty_dirs"]
        compression_level = self.task_launch_message.arguments["compression_level"]

        try:
            asset = self.services.agent_file_manager_service.get_asset_by_asset_id(
                asset_id=source_asset_id
            )
        except ResourceNotFoundError:
            raise AgentCapabilityExecutionError(
                message=(
                    f"Asset with ID '{source_asset_id}' not found. Hint: The "
                    f"pre-capability execution validation passed so the asset may have "
                    f"been deleted between tasking and execution."
                )
            ) from None

        is_dir = asset.is_directory
        target_name = asset.name

        await self.event_logger.update_progress(
            message=f"Starting upload of {'directory' if is_dir else 'file'} '{target_name}'",
            percent_complete=0,
        )

        # Get agent response to task launch message
        task_output_message = await self.recv_from_agent()
        if not task_output_message.success:
            return task_output_message.to_outcome()

        ack_window = _ack_window_for_chunk_size(chunk_size=chunk_size)
        chunks_since_ack = 0

        async def send_file(
            file_path: pathlib.Path, relative_path: str | None = None
        ) -> Failure | None:
            nonlocal chunks_since_ack
            display_path = relative_path if relative_path else target_name

            try:
                file_size = file_path.stat().st_size
                with open(file_path, mode="rb") as file:
                    # Announce the specific file only once it is opened and readable
                    await self.send_to_agent(
                        data={
                            "type": "file",
                            "path": display_path,
                            "size": file_size,
                        },
                    )
                    uploaded_bytes = 0
                    while True:
                        chunk = file.read(chunk_size)
                        if not chunk:
                            break

                        uploaded_bytes += len(chunk)
                        chunk = zlib.compress(chunk, level=compression_level)

                        # Send chunk payload
                        await self.send_to_agent(
                            data={"type": "chunk"},
                            payload=chunk,
                        )

                        await self.event_logger.update_progress(
                            message=f"Uploading {display_path}: {uploaded_bytes}/{file_size} bytes",
                            percent_complete=min(
                                100.0, round(uploaded_bytes / file_size * 100, 2)
                            )
                            if file_size > 0
                            else 0,
                        )

                        chunks_since_ack += 1
                        if chunks_since_ack >= ack_window:
                            ack = await self.recv_from_agent()
                            if not ack.success:
                                return Failure(task_output_message=ack)
                            if ack.data.get("type") != "ack":
                                await self.send_to_agent(data={"type": "abort"})
                                return Failure(
                                    message=(
                                        "The agent sent an unexpected reply while "
                                        f"acknowledging upload chunks: {ack.data.get('type')}"
                                    )
                                )
                            chunks_since_ack = 0
                # Signal file completion
                await self.send_to_agent(data={"type": "end_of_file"})
                return None
            except OSError as exc:
                reason = f"Failed to upload asset '{target_name}': {exc}"
                await self.event_logger.error(message=reason)
                await self.send_to_agent(data={"type": "abort"})
                return Failure(message=reason)

        async def send_directory(directory_path: pathlib.Path) -> Failure | None:
            if not directory_path.is_dir():
                reason = (
                    f"Failed to upload asset '{target_name}': "
                    f"directory does not exist on disk."
                )
                await self.event_logger.error(message=reason)
                await self.send_to_agent(data={"type": "abort"})
                return Failure(message=reason)

            await self.send_to_agent(
                data={
                    "type": "directory",
                    "path": target_name,
                },
            )

            def has_files(path: pathlib.Path) -> bool:
                for _, _, walk_files in os.walk(path):
                    if walk_files:
                        return True
                return False

            for root, dirs, files in os.walk(directory_path):
                root_path = pathlib.Path(root)
                if recursive:
                    kept_dirs = []
                    for directory in dirs:
                        dir_path = root_path / directory
                        if ignore_empty_dirs and not has_files(dir_path):
                            continue
                        kept_dirs.append(directory)
                        # Announce new directory
                        await self.send_to_agent(
                            data={
                                "type": "directory",
                                "path": dir_path.relative_to(directory_path).as_posix(),
                            },
                        )
                    dirs[:] = kept_dirs
                for file in files:
                    file_path = root_path / file
                    relative_path = file_path.relative_to(directory_path).as_posix()
                    if (
                        failure := await send_file(
                            file_path=file_path, relative_path=relative_path
                        )
                    ) is not None:
                        return failure

                if not recursive:
                    break
            return None

        # Process File / Directory
        if is_dir:
            transfer_failure = await send_directory(directory_path=asset.path)
        else:
            transfer_failure = await send_file(
                file_path=asset.path, relative_path=target_name
            )

        if transfer_failure is not None:
            return transfer_failure

        # Finalize and check the agent's final confirmation.
        await self.send_to_agent(data={"type": "end_of_transfer"})
        final_reply = await self.recv_from_agent()
        if not final_reply.success:
            return Failure(task_output_message=final_reply)

        await self.event_logger.success(
            message=f"Uploaded {'directory' if is_dir else 'file'} '{target_name}'"
        )
        return Success(message="Upload complete")
