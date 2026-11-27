from pathlib import Path

from consortium.client.models.client_models import Release
from consortium.client.utils.config_utils import load_config_model_from_json_file

# File directory path related config variables. This is necessary since it allows the
# client to be portable and not rely on hardcoded file paths even if they are relative
CONSORTIUM_ROOT = Path(__file__).resolve().parents[2]
RELEASE_JSON_FILE = CONSORTIUM_ROOT / "data" / "release.json"
CLIENT_CONFIG_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "client_config.json"
ALIASES_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "aliases.json"
LOGGING_CONFIG_JSON_FILE = CONSORTIUM_ROOT / "data" / "client" / "logging_config.json"

_cached_client_release: tuple[Path, Release] | None = None


def get_client_release() -> Release:
    global _cached_client_release
    if (
        _cached_client_release is not None
        and _cached_client_release[0] == RELEASE_JSON_FILE
    ):
        return _cached_client_release[1]

    release = load_config_model_from_json_file(
        path=RELEASE_JSON_FILE,
        model=Release,
        description="client release metadata",
    )
    _cached_client_release = (RELEASE_JSON_FILE, release)
    return release
