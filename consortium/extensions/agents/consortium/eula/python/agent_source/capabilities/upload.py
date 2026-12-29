import os
import zlib


def upload_capability(context):
    destination = context.arguments["destination"]
    expand = context.arguments["expand"]
    overwrite = context.arguments["overwrite"]
    ack_window = context.arguments.get("ack_window", 8)
    chunks_since_ack = 0

    if expand:
        destination = os.path.expandvars(destination)

    if os.path.exists(destination) and not overwrite:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to start upload. Path '{destination}' already exists.",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
    )

    current_file_handle = None
    try:
        header = context.connection.get_task_input_message_from_listener(
            expected_task_id=context.task_id,
        )
        header_type = header.data.get("type")
        if header_type == "abort":
            return
        if header_type not in ("file", "directory"):
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Unexpected upload header type: {header_type}",
            )
            return

        is_dir = header_type == "directory"

        if is_dir:
            # Ensure root destination exists if it's meant to be a directory upload
            try:
                os.makedirs(destination, exist_ok=True)
            except OSError as exc:
                context.connection.post_task_message_to_listener(
                    task_id=context.task_id,
                    success=False,
                    message=f"Failed to create directory '{destination}': {exc}",
                )
                return
        else:
            # For a single file the header is also the file announcement.
            relative_path = header.data["path"].replace("/", os.sep)
            if os.path.isdir(destination):
                current_file_path = os.path.join(destination, relative_path)
            else:
                current_file_path = destination
            parent_dir = os.path.dirname(current_file_path)
            try:
                if parent_dir:
                    os.makedirs(parent_dir, exist_ok=True)
                current_file_handle = open(current_file_path, "wb")
            except OSError as exc:
                context.connection.post_task_message_to_listener(
                    task_id=context.task_id,
                    success=False,
                    message=f"Failed to open '{current_file_path}' for writing: {exc}",
                )
                return

        while True:
            response = context.connection.get_task_input_message_from_listener(
                expected_task_id=context.task_id,
            )

            msg_type = response.data.get("type")

            if msg_type == "abort":
                return
            elif msg_type == "file":
                if not is_dir:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message="Received a file entry during a single-file upload.",
                    )
                    return

                if current_file_handle:
                    current_file_handle.close()
                    current_file_handle = None

                relative_path = response.data["path"].replace("/", os.sep)
                current_file_path = os.path.join(destination, relative_path)

                # Ensure the parent directory for the incoming file exists
                parent_dir = os.path.dirname(current_file_path)
                try:
                    if parent_dir:
                        os.makedirs(parent_dir, exist_ok=True)
                    current_file_handle = open(current_file_path, "wb")
                except OSError as exc:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message=f"Failed to open '{current_file_path}' for writing: {exc}",
                    )
                    return
            elif msg_type == "chunk":
                if response.payload is None:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message="Received upload chunk without a binary payload.",
                    )
                    return
                try:
                    # Decode and write the chunk
                    chunk = zlib.decompress(response.payload)
                except zlib.error as exc:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message=f"Failed to decompress file chunk: {exc}",
                    )
                    return
                try:
                    if current_file_handle:
                        current_file_handle.write(chunk)
                except OSError as exc:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message=f"Failed to write file chunk: {exc}",
                    )
                    return
                chunks_since_ack += 1
                if ack_window > 0 and chunks_since_ack >= ack_window:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=True,
                        data={"type": "ack"},
                    )
                    chunks_since_ack = 0
            elif msg_type == "directory":
                if not is_dir:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message="Received a directory entry during a single-file upload.",
                    )
                    return
                # Reconstruct and create empty/nested directories
                dir_path = os.path.join(
                    destination, response.data["path"].replace("/", os.sep)
                )
                try:
                    os.makedirs(dir_path, exist_ok=True)
                except OSError as exc:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message=f"Failed to create directory '{dir_path}': {exc}",
                    )
                    return
            elif msg_type == "end_of_file":
                if current_file_handle:
                    current_file_handle.close()
                    current_file_handle = None
            elif msg_type == "end_of_transfer":
                if current_file_handle:
                    current_file_handle.close()
                    current_file_handle = None
                context.connection.post_task_message_to_listener(
                    task_id=context.task_id,
                    success=True,
                )
                break
            else:
                context.connection.post_task_message_to_listener(
                    task_id=context.task_id,
                    success=False,
                    message=f"Unknown message type received during upload: {msg_type}",
                )
                break
    finally:
        if current_file_handle:
            current_file_handle.close()
