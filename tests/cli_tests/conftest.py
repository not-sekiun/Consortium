import pathlib

import pytest
import yaml

from consortium.server.services import paths_service


@pytest.fixture
def server_data_directory(tmp_path, monkeypatch) -> pathlib.Path:
    """Points every CLI command at an empty server data directory under `tmp_path`.

    The CLI has no option for the data directory: commands always use the default one
    under the project root. This patches the one function that names that default, so
    tests run real commands without touching the checkout's `data/server`.
    """
    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)
    directory = tmp_path / "server-data"
    directory.mkdir()
    monkeypatch.setattr(
        paths_service, "default_server_data_directory", lambda: directory
    )
    return directory


def write_server_config(path: pathlib.Path, database_file: pathlib.Path | None) -> None:
    """Writes a server configuration whose database is a SQLite file, or none."""
    database = (
        None
        if database_file is None
        else f"sqlite+aiosqlite:///{database_file.as_posix()}"
    )
    path.write_text(
        yaml.safe_dump({"server": {"database": {"url": database}}}), encoding="utf-8"
    )
