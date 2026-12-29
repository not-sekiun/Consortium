import urllib.error


def ping_capability(context):
    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
    )
    for _ in range(context.arguments["iterations"]):
        ping = context.connection.get_task_input_message_from_listener(
            expected_task_id=context.task_id,
        )
        if "sequence" not in ping.data:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message="Received ping input without a sequence number.",
            )
            return
        try:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=True,
                data={"sequence": ping.data["sequence"]},
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise
            continue
