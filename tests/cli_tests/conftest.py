import functools
import shutil

import pytest

from consortium.cli.context import CLIContext
from consortium.server.services.paths_service import PathsService


@pytest.fixture(autouse=True)
def seed_role_permissions_for_temporary_data_directories(monkeypatch):
    """Server service construction requires `role_permissions.json` in the data dir.

    Tests point `CLIContext` at empty temporary directories, so copy the shipped file
    in before services are built.
    """
    original = CLIContext.get_server_services
    default_role_permissions = PathsService().role_permissions_json_file

    @functools.wraps(original)
    def get_server_services(self):
        if self._server_services is None:
            directory = self.paths_service.server_data_directory
            target = self.paths_service.role_permissions_json_file
            if not target.exists() and directory != default_role_permissions.parent:
                directory.mkdir(parents=True, exist_ok=True)
                shutil.copy2(default_role_permissions, target)
        return original(self)

    monkeypatch.setattr(CLIContext, "get_server_services", get_server_services)
