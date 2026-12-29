import os


def cd_capability(context):
    path = context.arguments["path"]
    if context.arguments["expand"]:
        path = os.path.expandvars(path)

    try:
        os.chdir(path)
    except OSError as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to change directory to '{path}'. {exc}",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Changed directory to: {path}",
    )
