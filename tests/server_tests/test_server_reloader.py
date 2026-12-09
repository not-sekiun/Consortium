import pytest

# Private, but the reloader's only other entry is `main`, which starts a watchdog
# observer and a real server subprocess. This pure function is the part that decides
# what the restarted server is run with.
from consortium.server.server_reloader import _build_server_subprocess_arguments


@pytest.mark.parametrize(
    "entry_point", ["consortium.py", r"C:\Project With Spaces\consortium\__main__.py"]
)
@pytest.mark.parametrize("reload_flags", [["-r"], ["--reload"], ["-r", "--reload"]])
def test_restarted_server_keeps_every_argument_but_the_reload_flags(
    entry_point, reload_flags
):
    executable = r"C:\Program Files\Python 3.14\python.exe"
    assert _build_server_subprocess_arguments(
        executable=executable,
        argv=[
            entry_point,
            "server",
            "-s",
            "config with spaces.json",
            *reload_flags,
            "-l",
            "logging.json",
            "-d",
        ],
    ) == [
        executable,
        "-m",
        "consortium",
        "server",
        "-s",
        "config with spaces.json",
        "-l",
        "logging.json",
        "-d",
    ]
