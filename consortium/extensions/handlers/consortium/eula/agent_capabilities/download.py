import pathlib
import tempfile
import zlib

from consortium.framework.agents import (
    BaseAgentCapability,
    Failure,
    OpSec,
    Success,
    TaskLaunchMessageModel,
)
from consortium.framework.options import SingleValueOption

# Target uncompressed bytes the agent may send before waiting for a server ACK,
# converted to a chunk count from `chunk_size` and capped so tiny chunks still stay
# stoppable on cancellation or error.
_ACK_WINDOW_BYTES = 8 * 1024 * 1024
_MAX_ACK_WINDOW_CHUNKS = 64


def _ack_window_for_chunk_size(chunk_size: int) -> int:
    return min(_MAX_ACK_WINDOW_CHUNKS, max(1, _ACK_WINDOW_BYTES // chunk_size))


# The agent sends the paths, so one can be absolute or climb out with `..`. Returns `None`
# for a path that is not strictly inside `directory`, which has to be resolved already.
def _resolve_inside(directory: pathlib.Path, path: str) -> pathlib.Path | None:
    resolved = (directory / path.replace("\\", "/")).resolve()
    return (
        resolved
        if resolved != directory and resolved.is_relative_to(directory)
        else None
    )


class DownloadCapability(BaseAgentCapability):
    name = "download"
    description = "Download a file or directory from the agent"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="source",
            description="Path to the file or directory to download.",
            required=True,
            value_type=str,
        ),
        SingleValueOption(
            name="name",
            description=(
                "Display name for the downloaded artifact. Defaults to the source "
                "file or directory name."
            ),
            required=False,
            value_type=str,
            minimum_length=1,
        ),
        SingleValueOption(
            name="recursive",
            description="Download directory contents recursively. Ignored for files.",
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
            description="Skip empty directories during download.",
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
            description="Expand environment variables in source path.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
    }
    mitre_attack_techniques = {"T1041", "T1005", "T1560.002"}
    opsec_level = OpSec.MODERATE(
        reason=(
            "Reads files from disk and transmits compressed contents over the C2 "
            "channel, increasing outbound transfer volume."
        )
    )

    async def on_launch(
        self, task_launch_message: TaskLaunchMessageModel
    ) -> TaskLaunchMessageModel:
        # Remove `name` before sending — it is a server-side concern only.
        # Communicate the ACK window so server and agent stay in lockstep.
        task_launch_message.arguments.pop("name", None)
        task_launch_message.arguments["ack_window"] = _ack_window_for_chunk_size(
            chunk_size=task_launch_message.arguments["chunk_size"]
        )
        return task_launch_message

    # The agent waits for a reply after every ACK window, so it has to be told that the
    # server gave up on the download.
    async def _abort(self, reason: str) -> Failure:
        await self.send_to_agent(data={"type": "abort"})
        return Failure(message=reason)

    async def on_execute(self) -> Success | Failure | None:
        header = await self.recv_from_agent()
        if not header.success:
            return Failure(task_output_message=header)

        header_type = header.data.get("type")
        full_path = header.data.get("path")
        if header_type not in ("file", "directory") or not isinstance(full_path, str):
            return await self._abort(
                reason="The agent sent a malformed download header.",
            )

        chunk_size = self.task_launch_message.arguments["chunk_size"]
        ack_window = _ack_window_for_chunk_size(chunk_size=chunk_size)
        with tempfile.TemporaryDirectory() as temp_dir:
            # For a single file the header is also the file announcement.
            is_dir = header_type == "directory"
            # Only a name to show: what the agent calls the download must not choose
            # where it is written.
            path_basename = pathlib.Path(full_path).name
            content_path = pathlib.Path(temp_dir).resolve() / "content"
            current_file = None if is_dir else content_path
            current_name = path_basename
            current_file_size = 0 if is_dir else header.data.get("size", 0)
            downloaded_bytes = 0

            if is_dir:
                content_path.mkdir()
            else:
                content_path.touch()

            await self.event_logger.update_progress(
                message=f"Starting download of {header_type} '{full_path}'",
                percent_complete=0,
            )

            chunks_since_ack = 0

            while True:
                response = await self.recv_from_agent()
                if not response.success:
                    return Failure(task_output_message=response)

                match response.data.get("type"):
                    case "file":
                        if not is_dir:
                            return await self._abort(
                                reason=(
                                    "The agent sent a file entry during a single-file "
                                    "download."
                                )
                            )
                        raw_path = response.data.get("path")
                        if not isinstance(raw_path, str):
                            return await self._abort(
                                reason="The agent sent a file entry without a valid path."
                            )
                        current_file = _resolve_inside(
                            directory=content_path, path=raw_path
                        )
                        if current_file is None:
                            return await self._abort(
                                reason=(
                                    "The agent sent a file path outside the download: "
                                    f"'{raw_path}'"
                                )
                            )
                        if current_file.is_dir():
                            return await self._abort(
                                reason=(
                                    "The agent sent a file path that conflicts with an "
                                    f"existing directory: '{raw_path}'"
                                )
                            )
                        current_name = f"{path_basename}/{raw_path}"
                        current_file_size = response.data.get("size", 0)
                        downloaded_bytes = 0
                        await self.event_logger.update_progress(
                            message=f"Starting download of file '{raw_path}'",
                            percent_complete=0,
                        )
                        current_file.parent.mkdir(parents=True, exist_ok=True)
                        current_file.touch()
                    case "chunk":
                        if current_file is None:
                            return await self._abort(
                                reason=(
                                    "The agent sent a file chunk without an active file."
                                )
                            )
                        if response.payload is None:
                            return await self._abort(
                                reason="The agent sent a file chunk without a payload."
                            )
                        # A few bytes can decompress into gigabytes, so no more is
                        # decompressed than shows that a chunk is too large.
                        decompressor = zlib.decompressobj()
                        try:
                            chunk = decompressor.decompress(
                                await response.payload.read(), chunk_size + 1
                            )
                        except zlib.error as exc:
                            return await self._abort(
                                reason=f"Failed to decompress file chunk: {exc}"
                            )
                        if len(chunk) > chunk_size or not decompressor.eof:
                            return await self._abort(
                                reason=(
                                    "The agent sent a file chunk that is incomplete or "
                                    f"larger than {chunk_size} bytes."
                                )
                            )
                        downloaded_bytes += len(chunk)
                        percent_complete = (
                            min(
                                100.0,
                                max(
                                    0.0,
                                    round(
                                        downloaded_bytes / current_file_size * 100, 2
                                    ),
                                ),
                            )
                            if isinstance(current_file_size, (int, float))
                            and not isinstance(current_file_size, bool)
                            and current_file_size > 0
                            else 0
                        )
                        await self.event_logger.update_progress(
                            message=(
                                f"Downloading {current_name}: "
                                f"{downloaded_bytes}/{current_file_size} bytes"
                            ),
                            percent_complete=percent_complete,
                        )
                        with current_file.open("ab") as file:
                            file.write(chunk)
                        chunks_since_ack += 1
                        if chunks_since_ack >= ack_window:
                            await self.send_to_agent(data={"type": "ack"})
                            chunks_since_ack = 0
                    case "directory":
                        if not is_dir:
                            return await self._abort(
                                reason=(
                                    "The agent sent a directory entry during a "
                                    "single-file download."
                                )
                            )
                        raw_path = response.data.get("path")
                        if not isinstance(raw_path, str):
                            return await self._abort(
                                reason=(
                                    "The agent sent a directory entry without a valid "
                                    "path."
                                )
                            )
                        directory = _resolve_inside(
                            directory=content_path, path=raw_path
                        )
                        if directory is None:
                            return await self._abort(
                                reason=(
                                    "The agent sent a directory path outside the "
                                    f"download: '{raw_path}'"
                                )
                            )
                        if directory.exists() and not directory.is_dir():
                            return await self._abort(
                                reason=(
                                    "The agent sent a directory path that conflicts "
                                    f"with an existing file: '{raw_path}'"
                                )
                            )
                        await self.event_logger.update_progress(
                            message=f"Created new directory '{raw_path}'",
                            percent_complete=100,
                        )
                        directory.mkdir(parents=True, exist_ok=True)
                    case "end_of_file":
                        await self.event_logger.artifact(
                            message=f"Downloaded file '{current_name}'"
                        )
                        if is_dir:
                            current_file = None
                    case "end_of_transfer":
                        artifact_name = (
                            self.task_launch_message.arguments["name"] or path_basename
                        )
                        if is_dir:
                            await self.event_logger.artifact(
                                message=f"Downloaded directory '{full_path}'"
                            )
                            await (
                                self.services.agent_file_manager.add_artifact_directory(
                                    path=content_path,
                                    name=artifact_name,
                                )
                            )
                        else:
                            await self.services.agent_file_manager.add_artifact_file(
                                path=content_path,
                                name=artifact_name,
                            )
                        return Success(message="Download complete")
                    case unknown:
                        return await self._abort(
                            reason=(
                                f"Unknown message type received during download: {unknown}"
                            )
                        )
