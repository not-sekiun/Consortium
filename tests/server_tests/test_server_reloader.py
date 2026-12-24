import pathlib

import pytest

# Private, but the reloader's only other entry is `main`, which starts a watchdog
# observer and a real server subprocess. These pure functions are the parts that
# decide what is watched and what the restarted server is run with.
from consortium.server.server_reloader import (
    _build_server_subprocess_arguments,
    _observed_directories,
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
