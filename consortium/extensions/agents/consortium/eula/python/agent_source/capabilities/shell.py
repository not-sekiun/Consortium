import os
import platform
import subprocess


def shell_capability(context):
    command = context.arguments["command"]
    timeout = context.arguments["timeout"]
    blind = context.arguments["blind"]
    shell = context.arguments["shell"]

    if shell and not os.path.exists(shell):
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=(
                f"Failed to execute command '{command}'. The provided shell binary "
                "file path does not exist."
            ),
        )
        return

    if platform.system() == "Windows" and shell is None:
        if os.path.exists(
            "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
        ):
            shell = "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
        else:
            shell = "C:\\Windows\\System32\\cmd.exe"

    if blind:
        try:
            subprocess.Popen(
                command,
                shell=True,
                executable=shell,
            )
        except OSError as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Failed to execute command '{command}'. {exc}",
            )
            return
        output = f"Executed command '{command}' blind."
    else:
        try:
            output = subprocess.run(  # noqa: UP022
                command,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                executable=shell,
            )
        except subprocess.TimeoutExpired:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=(
                    f"Failed to execute command '{command}'. Command timed out "
                    f"after {timeout} second(s)."
                ),
            )
            return
        except OSError as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Failed to execute command '{command}'. {exc}",
            )
            return

        output = (output.stdout + output.stderr).decode("utf-8", errors="ignore")

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=output,
    )
