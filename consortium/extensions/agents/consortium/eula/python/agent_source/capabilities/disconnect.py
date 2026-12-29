import time


def disconnect_capability(context):
    duration = context.arguments["duration"]
    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=(
            f"Agent is disconnecting and waiting {duration} second(s) "
            "before attempting to reconnect..."
        ),
    )
    time.sleep(duration)
    return True  # Signal to disconnect
