import pathlib
from unittest.mock import MagicMock

# Repo root, resolved from tests/services_tests/mocks/paths_service.py
_CONSORTIUM_ROOT = pathlib.Path(__file__).resolve().parents[3]


def make_mock_paths_service(
    *,
    consortium_root: pathlib.Path = _CONSORTIUM_ROOT,
    extensions_directory: pathlib.Path | None = None,
) -> MagicMock:
    # Lightweight stand-in for PathsService. Threads real filesystem paths into the
    # services under test without triggering the real PathsService startup validation
    # and directory auto-creation side effects. Only the attributes a service actually
    # reads need to be provided; the rest remain unconfigured MagicMock attributes.
    paths_service = MagicMock()
    paths_service.consortium_root = consortium_root
    paths_service.extensions_directory = extensions_directory
    return paths_service
