import os
import shutil


def cp_capability(context):
    source = context.arguments["source"]
    destination = context.arguments["destination"]
    recursive = context.arguments["recursive"]
    expand = context.arguments["expand"]
    overwrite = context.arguments["overwrite"]

    if expand:
        source = os.path.expandvars(source)
        destination = os.path.expandvars(destination)

    if os.path.exists(destination) and not overwrite:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=(
                f"Failed to copy '{source}' to '{destination}'. Destination path "
                f"already exists and overwrite option is not set."
            ),
        )
        return

    try:
        if os.path.isdir(source):
            if recursive:
                src_real = os.path.realpath(source)
                dst_real = os.path.realpath(destination)
                try:
                    common = os.path.commonpath([src_real, dst_real])
                except ValueError:
                    common = None
                if common == src_real or common == dst_real:
                    context.connection.post_task_message_to_listener(
                        task_id=context.task_id,
                        success=False,
                        message=(
                            f"Failed to copy '{source}' to '{destination}'. "
                            "Source and destination directories overlap."
                        ),
                    )
                    return
                if os.path.lexists(destination):
                    if os.path.isdir(destination) and not os.path.islink(destination):
                        shutil.rmtree(destination)
                    else:
                        os.remove(destination)
                shutil.copytree(source, destination)
            else:
                context.connection.post_task_message_to_listener(
                    task_id=context.task_id,
                    success=False,
                    message=(
                        f"Failed to copy '{source}' to '{destination}'. Source path to "
                        "be copied is a directory but the recursive option was not "
                        "set."
                    ),
                )
                return
        else:
            shutil.copy2(source, destination)
    except (OSError, shutil.Error) as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to copy '{source}' to '{destination}'. {exc}",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Copied '{source}' to '{destination}'.",
    )
