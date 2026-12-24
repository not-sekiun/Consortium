import pathlib
import sys
import time

import pytest
from watchdog.events import DirModifiedEvent, FileModifiedEvent, FileOpenedEvent

# Private, because `main` runs until Ctrl+C. The pure functions decide what is watched and
# what the restarted server is run with.
from consortium.server.server_reloader import (
    _build_server_subprocess_arguments,
    _FileChangeHandler,
    _observed_directories,
    _ServerSubprocessManager,
)


@pytest.mark.parametrize(
    "entry_point", ["consortium.py", r"C:\Project With Spaces\consortium\__main__.py"]
)
@pytest.mark.parametrize("reload_flags", [["-r"], ["--reload"], ["-r", "--reload"]])
def test_restarted_server_keeps_every_argument_but_the_reload_flags(
    entry_point, reload_flags
):
    executable = r"C:\Program Files\Python 3.14\python.exe"
    consortium_root = pathlib.Path(r"C:\Project With Spaces")
    assert _build_server_subprocess_arguments(
        executable=executable,
        consortium_root=consortium_root,
        argv=[
            entry_point,
            "server",
            "-s",
            "config with spaces.yaml",
            *reload_flags,
            "--log-level",
            "WARNING",
            "-d",
        ],
    ) == [
        executable,
        str(consortium_root / "consortium.py"),
        "server",
        "-s",
        "config with spaces.yaml",
        "--log-level",
        "WARNING",
        "-d",
    ]


def test_the_whole_extensions_directory_is_watched(tmp_path):
    # Extensions can live anywhere under the extensions directory, not only in the
    # category folders, so a change to one outside them still restarts the server.
    assert _observed_directories(consortium_root=tmp_path) == [
        str((tmp_path / "consortium" / "extensions").resolve())
    ]


# Stands for a server that takes a moment to shut down. `wrapped` runs it in a second
# process, as a server that installed an extension's packages runs on Windows.
_SERVER = """
import asyncio, pathlib, signal, subprocess, sys
log = pathlib.Path(sys.argv[1])
def say(text):
    with log.open("a") as file:
        file.write(text + "\\n")
async def main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(
                getattr(signal, name), lambda *_: loop.call_soon_threadsafe(stop.set)
            )
    say("started")
    await stop.wait()
    await asyncio.sleep(0.5)
    say("shut down")
if sys.argv[2:] == ["wrapped"]:
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    sys.exit(subprocess.run([sys.executable, __file__, sys.argv[1]]).returncode)
asyncio.run(main())
"""


@pytest.mark.parametrize("wrapped", [[], ["wrapped"]], ids=["direct", "wrapped"])
def test_the_server_shuts_down_before_it_is_started_again(tmp_path, wrapped):
    server, log = tmp_path / "server.py", tmp_path / "log"
    server.write_text(_SERVER, encoding="utf-8")

    def wait_for(lines):
        deadline = time.monotonic() + 20
        while not log.exists() or log.read_text().splitlines() != lines:
            assert time.monotonic() < deadline, log.exists() and log.read_text()
            time.sleep(0.05)

    manager = _ServerSubprocessManager(
        server_subprocess_arguments=[sys.executable, str(server), str(log), *wrapped]
    )
    try:
        wait_for(["started"])
        manager.restart_server()
        wait_for(["started", "shut down", "started"])
        manager.stop_server()
        assert log.read_text().splitlines()[-1] == "shut down"
    finally:
        manager.kill_server()


def test_a_change_restarts_the_server_once_it_has_been_quiet(monkeypatch):
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    handler = _FileChangeHandler()

    handler.on_any_event(FileOpenedEvent("plugin.py"))
    handler.on_any_event(FileModifiedEvent("plugins/__pycache__/plugin.pyc"))
    handler.on_any_event(DirModifiedEvent("plugins"))
    now += 10
    assert not handler.take_change()

    handler.on_any_event(FileModifiedEvent("plugin.py"))
    now += 0.8
    handler.on_any_event(FileModifiedEvent("plugin.py"))
    now += 0.8
    assert not handler.take_change()
    now += 0.8
    assert handler.take_change()
    assert not handler.take_change()
