import time


def sleep_capability(context):
    duration = context.arguments["duration"]
    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Agent is sleeping for {duration} seconds...",
    )
    time.sleep(duration)
