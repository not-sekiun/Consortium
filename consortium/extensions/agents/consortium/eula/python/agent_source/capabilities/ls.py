import os
import stat
from datetime import datetime, timezone


def ls_capability(context):
    path = context.arguments["path"]
    expand = context.arguments["expand"]

    if expand:
        path = os.path.expandvars(path)

    try:
        entries = []
        with os.scandir(path) as dir_entry_iter:
            for entry in dir_entry_iter:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                try:
                    mod_time = datetime.fromtimestamp(
                        st.st_mtime,
                        tz=timezone.utc,  # noqa: UP017 (the agent supports Python 3.6+)
                    ).isoformat()
                except (OSError, OverflowError, ValueError):  # fmt: skip
                    mod_time = datetime.fromtimestamp(
                        0,
                        tz=timezone.utc,  # noqa: UP017 (the agent supports Python 3.6+)
                    ).isoformat()
                entries.append(
                    {
                        "name": entry.name,
                        "is_dir": entry.is_dir(follow_symlinks=False),
                        "is_symlink": entry.is_symlink(),
                        "size": st.st_size,
                        "mod_time": mod_time,
                        "mode": stat.filemode(st.st_mode),
                    }
                )
    except OSError as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Failed to list directory for '{path}'. {exc}",
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=f"Successfully listed directory '{path}'",
        data={"entries": entries},
    )
