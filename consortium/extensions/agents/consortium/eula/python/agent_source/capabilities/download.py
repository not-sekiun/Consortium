import os
import zlib


def download_capability(context):
    source = context.arguments["source"]
    recursive = context.arguments["recursive"]
    chunk_size = context.arguments["chunk_size"]
    ignore_empty_dirs = context.arguments["ignore_empty_dirs"]
    compression_level = context.arguments["compression_level"]
    expand = context.arguments["expand"]
    ack_window = context.arguments.get("ack_window", 8)
    chunks_since_ack = 0

    if expand:
        source = os.path.expandvars(source)

    if not os.path.exists(source):
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to start download. Path '{source}' does not exist.",
        )
        return

    def send_file(file_path, relative_path=None):
        nonlocal chunks_since_ack
        try:
            with open(file_path, mode="rb") as file:
                file_size = os.fstat(file.fileno()).st_size
                context.connection.post_task_message_to_listener(
                    task_id=context.task_id,
                    success=True,
                    data={
                        "type": "file",
                        # Exclude the base dir within the relative path
                        "path": relative_path.replace(os.sep, "/")
                        if relative_path
                        else os.path.basename(os.path.abspath(file_path)),
                        "size": file_size,
                    },
                )
                while True:
                    chunk = file.read(chunk_size)
                    if not chunk:
                        break
                    chunk = zlib.compress(chunk, level=compression_level)
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=True,
                        data={
                            "type": "chunk",
                        },
                        payload=chunk,
                    )
                    chunks_since_ack += 1
                    if ack_window > 0 and chunks_since_ack >= ack_window:
                        ack = context.connection.get_task_input_message_from_listener(
                            expected_task_id=context.task_id,
                        )
                        if ack.data.get("type") != "ack":
                            return False
                        chunks_since_ack = 0
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=True,
                data={
                    "type": "end_of_file",
                },
            )
            return True
        except OSError as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Failed to read file '{file_path}': {exc}",
            )
            return False

    def send_directory(directory_path):
        def has_files(path):
            def _raise_error(exc):
                raise exc

            for _, _, walk_files in os.walk(path, onerror=_raise_error):
                if walk_files:
                    return True
            return False

        dir_name = os.path.basename(os.path.abspath(directory_path)) or directory_path
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=True,
            data={"type": "directory", "path": dir_name},
        )
        for root, dirs, files in os.walk(directory_path):
            if recursive:
                kept_dirs = []
                for directory in dirs:
                    dir_path = os.path.join(root, directory)
                    if ignore_empty_dirs:
                        try:
                            if not has_files(dir_path):
                                continue
                        except OSError as exc:
                            context.connection.post_task_message_to_listener(
                                task_id=context.task_id,
                                success=False,
                                message=(
                                    f"Failed to inspect directory '{dir_path}': {exc}"
                                ),
                            )
                            return False
                    kept_dirs.append(directory)
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=True,
                        data={
                            "type": "directory",
                            # Exclude the base dir within the relative path
                            "path": os.path.relpath(dir_path, directory_path).replace(
                                os.sep, "/"
                            ),
                        },
                    )
                dirs[:] = kept_dirs
            for file in files:
                file_path = os.path.join(root, file)
                relative_path = os.path.relpath(file_path, directory_path)
                if not send_file(file_path=file_path, relative_path=relative_path):
                    return False
            if not recursive:
                break
        return True

    if os.path.isfile(source):
        transfer_succeeded = send_file(file_path=source)
    elif os.path.isdir(source):
        transfer_succeeded = send_directory(directory_path=source)
    else:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to start download. Path '{source}' is not a file or directory.",
        )
        return

    if transfer_succeeded:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=True,
            data={"type": "end_of_transfer"},
        )
