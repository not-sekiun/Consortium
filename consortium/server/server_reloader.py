import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime

from prompt_toolkit import HTML, print_formatted_text
from prompt_toolkit.output import ColorDepth
from watchdog.events import (
    EVENT_TYPE_CREATED,
    EVENT_TYPE_DELETED,
    EVENT_TYPE_MODIFIED,
    EVENT_TYPE_MOVED,
    FileSystemEvent,
    FileSystemEventHandler,
)
from watchdog.observers import Observer

# How long a server is given to shut down before it is killed.
_SHUTDOWN_TIMEOUT_SECONDS = 60
# A file is often saved as several events, so the server restarts once there have been none
# for this long.
_QUIET_SECONDS = 1.0
# Set for the server that the reloader runs. It gets the reloader's own arguments, in which
# the reload flag can be written in many ways, such as `-rs FILE`.
_STARTED_BY_RELOADER = "CONSORTIUM_STARTED_BY_RELOADER"


def is_started_by_reloader() -> bool:
    return _STARTED_BY_RELOADER in os.environ


class _ServerSubprocessManager:
    def __init__(self, server_subprocess_arguments: list[str]):
        self._server_subprocess_arguments = server_subprocess_arguments
        self._process: subprocess.Popen | None = None

    # The server runs in a process group of its own, so that a signal can be sent to it and
    # to the process that it runs in after a dependency sync, but not to the reloader.
    def start_server(self) -> None:
        environment = {**os.environ, _STARTED_BY_RELOADER: "1"}
        if sys.platform == "win32":
            self._process = subprocess.Popen(
                self._server_subprocess_arguments,
                env=environment,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        else:
            self._process = subprocess.Popen(
                self._server_subprocess_arguments, env=environment, process_group=0
            )

    def stop_server(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        if sys.platform == "win32":
            self._process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(self._process.pid, signal.SIGTERM)
        try:
            self._process.wait(timeout=_SHUTDOWN_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            self.kill_server()

    def kill_server(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(self._process.pid)],
                capture_output=True,
            )
        else:
            os.killpg(self._process.pid, signal.SIGKILL)
        self._process.wait()

    def restart_server(self) -> None:
        self.stop_server()
        self.start_server()


# Runs on the observer's thread, and only notes when the last change was: the main thread
# restarts the server, however long that takes, without missing a change made meanwhile.
class _FileChangeHandler(FileSystemEventHandler):
    def __init__(self):
        self._last_change: float | None = None

    def on_any_event(self, event: FileSystemEvent) -> None:
        # Files that are only read raise events too, and loading an extension writes a
        # `__pycache__`, which also changes the directory it is in.
        if event.is_directory and event.event_type == EVENT_TYPE_MODIFIED:
            return
        if (
            event.event_type
            in (
                EVENT_TYPE_CREATED,
                EVENT_TYPE_DELETED,
                EVENT_TYPE_MODIFIED,
                EVENT_TYPE_MOVED,
            )
            and "__pycache__" not in pathlib.Path(os.fsdecode(event.src_path)).parts
        ):
            self._last_change = time.monotonic()

    def take_change(self) -> bool:
        last_change = self._last_change
        if last_change is None or time.monotonic() - last_change < _QUIET_SECONDS:
            return False
        self._last_change = None
        return True


def _print_delimiter_text(text: str, color: bool) -> None:
    terminal_width = shutil.get_terminal_size(fallback=(80, 24)).columns
    if terminal_width < len(text) + 2:
        output = text
    else:
        text = f" {text} "
        padding = (terminal_width - len(text)) // 2
        output = "=" * padding + text + "=" * padding
    print_formatted_text(
        HTML(f"<b><ansigreen>{output}</ansigreen></b>"),
        color_depth=None if color else ColorDepth.DEPTH_1_BIT,
    )


def _observed_directories(consortium_root: pathlib.Path) -> list[str]:
    # The whole extensions directory: the server finds extensions anywhere under it,
    # not only in the category folders.
    return [str((consortium_root / "consortium" / "extensions").resolve())]


def _build_server_subprocess_arguments(
    executable: str, consortium_root: pathlib.Path, argv: list[str]
) -> list[str]:
    # The entry point script is run by its absolute path rather than with
    # `-m consortium`: the project is not installed into the environment, so `-m`
    # only finds the package when the working directory is the project root.
    return [executable, str(consortium_root / "consortium.py"), *argv[1:]]


def main(consortium_root: pathlib.Path, color: bool) -> None:
    _print_delimiter_text(
        f"[{datetime.now().isoformat()}] Starting server with framework reloading "
        f"enabled...",
        color=color,
    )
    server_subprocess_arguments = _build_server_subprocess_arguments(
        executable=sys.executable,
        consortium_root=consortium_root,
        argv=sys.argv,
    )
    server_subprocess_manager = _ServerSubprocessManager(
        server_subprocess_arguments=server_subprocess_arguments,
    )
    event_handler = _FileChangeHandler()

    observer = Observer()
    for directory in _observed_directories(consortium_root=consortium_root):
        observer.schedule(event_handler, directory, recursive=True)
    # The server is not in the reloader's process group, so the reloader has to stop it when
    # it is told to stop itself.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if sys.platform == "win32":
        signal.signal(signal.SIGBREAK, signal.default_int_handler)

    # Everything that can fail comes before the server, which nothing would stop then.
    observer.start()
    try:
        server_subprocess_manager.start_server()
        while True:
            time.sleep(0.2)
            if event_handler.take_change():
                _print_delimiter_text(
                    f"[{datetime.now().isoformat()}] Detected file change. Reloading "
                    f"server...",
                    color=color,
                )
                server_subprocess_manager.restart_server()
    except KeyboardInterrupt:
        pass
    finally:
        # Before anything else: a second Ctrl+C elsewhere would leave the server running.
        try:
            _print_delimiter_text(
                f"[{datetime.now().isoformat()}] Stopping server...",
                color=color,
            )
            server_subprocess_manager.stop_server()
        except KeyboardInterrupt:
            # Ctrl+C a second time gives up on the shutdown.
            server_subprocess_manager.kill_server()
        observer.stop()
        observer.join()
