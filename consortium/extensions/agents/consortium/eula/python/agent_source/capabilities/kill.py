import sys


def kill_capability(context):
    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message="Agent is killing itself...",
    )
    sys.exit(0)
