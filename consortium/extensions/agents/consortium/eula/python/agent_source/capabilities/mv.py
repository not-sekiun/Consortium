import os
import shutil


def mv_capability(context):
    source = context.arguments["source"]
    destination = context.arguments["destination"]
    expand = context.arguments["expand"]

    if expand:
        source = os.path.expandvars(source)
        destination = os.path.expandvars(destination)

    try:
        shutil.move(source, destination)
    except (OSError, shutil.Error) as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to move '{source}' to '{destination}'. {exc}.",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Successfully moved '{source}' to '{destination}'.",
    )
