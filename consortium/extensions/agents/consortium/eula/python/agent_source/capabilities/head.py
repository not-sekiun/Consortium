import os


def head_capability(context):
    path = context.arguments["path"]
    lines = context.arguments.get("lines", 10)
    expand = context.arguments.get("expand", True)

    if expand:
        path = os.path.expandvars(path)

    if lines < 0:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to read file '{path}'. 'lines' must be >= 0.",
        )
        return

    try:
        collected = []
        with open(path, encoding="utf-8", newline="") as file:
            for _ in range(lines):
                line = file.readline()
                if not line:
                    break
                collected.append(line)
    except (OSError, UnicodeDecodeError) as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to read file '{path}'. {exc}.",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message="".join(collected),
    )
