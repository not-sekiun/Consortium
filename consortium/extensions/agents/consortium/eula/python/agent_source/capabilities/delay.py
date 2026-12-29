def delay_capability(context):
    duration = context.arguments["duration"]
    jitter = context.arguments["jitter"]
    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=(
            f"Agent is updating delay to '{duration}' second(s) with a "
            f"jitter of '{jitter}'"
        ),
    )
    context.connection.sleep_time = duration
    context.connection.sleep_time_jitter = jitter
