import os
import shutil


def rm_capability(context):
    path = context.arguments["path"]
    recursive = context.arguments["recursive"]
    expand = context.arguments["expand"]

    if expand:
        path = os.path.expandvars(path)

    try:
        is_junction = getattr(os.path, "isjunction", lambda p: False)(path)
        if is_junction:
            os.rmdir(path)
        elif os.path.isdir(path) and not os.path.islink(path):
            if recursive:
                shutil.rmtree(path)
            else:
                os.rmdir(path)
        else:
            os.remove(path)
    except OSError as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to remove '{path}'. {exc}.",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Successfully removed '{path}'.",
    )
