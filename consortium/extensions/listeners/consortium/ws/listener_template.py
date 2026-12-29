from consortium.framework.framework_types import JSONObject
from consortium.framework.listeners import BaseListenerTemplate
from consortium.framework.options import (
    ListValueOption,
    SingleValueOption,
    validate_is_ip_address,
    validate_is_url_path,
)
from consortium.framework.signal_exceptions import (
    OptionValueValidationError,
)

from .listener import Listener


def _validate_ws_listener_parameters(parameters: JSONObject) -> None:
    """Validate that WebSocket paths and normalized staging prefixes are unique."""
    ws_paths = parameters["ws_url_paths"]
    assert isinstance(ws_paths, list)
    unique_ws_paths: set[str] = set()
    for element in ws_paths:
        assert isinstance(element, str)
        if element in unique_ws_paths:
            raise OptionValueValidationError(
                f"The provided WebSocket URL path '{element}' is duplicated.",
            )
        unique_ws_paths.add(element)

    staging_prefixes = parameters["staging_url_path_prefixes"]
    assert isinstance(staging_prefixes, list)
    normalized_staging_prefixes: set[str] = set()
    for prefix in staging_prefixes:
        assert isinstance(prefix, str)
        normalized_prefix = prefix.rstrip("/") or "/"
        if normalized_prefix in normalized_staging_prefixes:
            raise OptionValueValidationError(
                f"The provided staging URL path prefix '{prefix}' duplicates another "
                f"staging prefix after normalization ('{normalized_prefix}').",
            )
        normalized_staging_prefixes.add(normalized_prefix)


class ListenerTemplate(BaseListenerTemplate):
    label = "consortium.listeners.ws_consortium"
    name = "Consortium WebSocket Listener"
    description = (
        "The canonical Consortium push-based listener implementation that communicates "
        "over persistent WebSocket connections with a JSON and binary frame protocol."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    listener = Listener
    listener_type = "ws_consortium"
    options = {
        SingleValueOption(
            name="local_host",
            description=(
                "Local host interface for the listener to bind to when "
                "listening for agents."
            ),
            required=True,
            default_value="0.0.0.0",
            value_type=str,
            validating_function=validate_is_ip_address,
        ),
        SingleValueOption(
            name="local_port",
            description=(
                "Local port for the listener to bind on when listening for agents."
            ),
            required=True,
            default_value=1337,
            value_type=int,
            greater_than_or_equal_to=0,
            less_than_or_equal_to=65535,
        ),
        ListValueOption(
            name="ws_url_paths",
            description=(
                "List of URL paths where agents upgrade to a WebSocket connection."
            ),
            required=True,
            default_value=["/ws"],
            allow_duplicates=False,
            minimum_elements=1,
            value_type=str,
            validating_function=validate_is_url_path,
        ),
        SingleValueOption(
            name="heartbeat",
            description=(
                "Interval in seconds between WebSocket ping frames for dead-peer "
                "detection. Set to 0 to disable heartbeats."
            ),
            required=False,
            default_value=30.0,
            value_type=float,
            greater_than_or_equal_to=0.0,
        ),
        SingleValueOption(
            name="enable_staging",
            description=(
                "Enable HTTP GET staging routes on this listener to serve registered "
                "stages from StagingService."
            ),
            required=False,
            default_value=False,
            value_type=bool,
        ),
        ListValueOption(
            name="staging_url_path_prefixes",
            description=(
                "List of URL path prefixes under which registered stages are served "
                "when staging is enabled (for example, '/stage' serves "
                "'/stage/<key_or_stage_id>' and '/' serves '/<key_or_stage_id>')."
            ),
            required=False,
            default_value=["/stage"],
            allow_duplicates=False,
            minimum_elements=1,
            value_type=str,
            validating_function=validate_is_url_path,
        ),
    }
    validating_function = _validate_ws_listener_parameters

    def resolve_listener_endpoint(self, parameters: JSONObject) -> str:
        host = str(parameters["local_host"])
        if ":" in host and not (host.startswith("[") and host.endswith("]")):
            host = f"[{host}]"
        return f"ws://{host}:{parameters['local_port']}"
