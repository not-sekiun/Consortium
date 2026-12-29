import os
import subprocess
import sys


def open_capability(context):
    path = context.arguments["path"]
    if sys.platform == "win32":
        try:
            os.startfile(path)
        except OSError as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Failed to open file '{path}': {exc}",
            )
            return
    else:
        cmd = ["open", path] if sys.platform == "darwin" else ["xdg-open", path]
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Failed to open file '{path}': {exc}",
            )
            return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Opened '{path}'.",
    )
