import ctypes
import os
import signal
import sys

from ._process_helpers import _list_processes


def _kill_process_windows(pid):
    from ctypes import wintypes

    if pid > 0xFFFFFFFF:
        raise OSError(f"PID {pid} is out of range for Windows.")

    process_terminate = 0x0001
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    handle = k32.OpenProcess(process_terminate, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not k32.TerminateProcess(handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(handle)


def pkill_capability(context):
    pids = context.arguments.get("pids") or []
    name = context.arguments.get("name")
    force = context.arguments["force"]

    if not isinstance(pids, list) or any(
        not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 for pid in pids
    ):
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=(
                f"Failed to terminate processes. All PIDs must be positive integers: {pids}"
            ),
        )
        return

    if not pids and not name:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=(
                "Failed to terminate processes. At least one of 'pids' or 'name' "
                "must be provided."
            ),
        )
        return

    target_pids = []
    seen_pids = set()
    for pid in pids:
        if pid not in seen_pids:
            seen_pids.add(pid)
            target_pids.append(pid)

    if name:
        try:
            running_processes = _list_processes()
        except (OSError, NotImplementedError) as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Failed to list processes for name match '{name}'. {exc}",
            )
            return

        needle = name.lower()
        self_pid = os.getpid()
        for proc in sorted(running_processes, key=lambda item: item["pid"]):
            proc_pid = proc["pid"]
            if (
                proc_pid > 0
                and proc_pid != self_pid
                and needle in proc["name"].lower()
                and proc_pid not in seen_pids
            ):
                seen_pids.add(proc_pid)
                target_pids.append(proc_pid)

    if not target_pids:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"No running processes matched '{name}'.",
            data={"killed": [], "failed": []},
        )
        return

    killed = []
    failed = []
    sig_name = "SIGKILL" if force else "SIGTERM"
    for pid in target_pids:
        try:
            if sys.platform == "win32":
                _kill_process_windows(pid)
            else:
                sig = signal.SIGKILL if force else signal.SIGTERM
                os.kill(pid, sig)
            killed.append(pid)
        except (OSError, OverflowError) as exc:
            failed.append({"pid": pid, "error": str(exc)})

    action_prefix = "Terminated" if sys.platform == "win32" else f"Sent {sig_name} to"
    parts = []
    if killed:
        pid_list = ", ".join(str(pid) for pid in killed)
        parts.append(f"{action_prefix} {len(killed)} process(es): {pid_list}.")
    if failed:
        failure_details = "; ".join(
            f"{entry['pid']} ({entry['error']})" for entry in failed
        )
        parts.append(
            f"Failed to terminate {len(failed)} process(es): {failure_details}."
        )

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=not failed,
        message=" ".join(parts),
        data={"killed": killed, "failed": failed},
    )
