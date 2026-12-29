from ._process_helpers import _list_processes


def ps_capability(context):
    try:
        processes = _list_processes()
    except (OSError, NotImplementedError) as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to list processes. {exc}",
        )
        return

    processes.sort(key=lambda proc: proc["pid"])
    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Listed {len(processes)} process(es).",
        data={"processes": processes},
    )
