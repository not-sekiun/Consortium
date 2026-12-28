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


def _validate_all_url_endpoints_unique(
    parameters: JSONObject,
) -> None:
    """
    Validates that the sets of the tasks, results, and registration URL paths are
    mutually disjoint, and that normalized staging URL path prefixes are unique.
    """
    all_url_paths = (
        parameters["tasks_url_paths"]
        + parameters["results_url_paths"]
        + parameters["registration_url_paths"]
    )
    unique_elements = set()
    for element in all_url_paths:
        if element in unique_elements:
            raise OptionValueValidationError(
                f"The provided URL path '{element}' is not unique among the tasks, "
                f"results, and registration URL paths.",
            )
        unique_elements.add(element)

    staging_prefixes = parameters["staging_url_path_prefixes"]
    assert isinstance(staging_prefixes, list)
    normalized_staging_prefixes = set()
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
    label = "consortium.listeners.http_consortium"
    name = "Consortium HTTP Listener"
    description = (
        "The canonical Consortium listener implementation that communicates over the "
        "HTTP transport with a custom JSON-based protocol."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    listener = Listener
    listener_type = "http_consortium"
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
            name="tasks_url_paths",
            description="List of available URL paths for agents to query tasks from.",
            required=True,
            default_value=["/tasks"],
            allow_duplicates=False,
            value_type=str,
            validating_function=validate_is_url_path,
        ),
        ListValueOption(
            name="results_url_paths",
            description=(
                "List of available URL paths for agents to submit results to."
            ),
            required=True,
            default_value=["/results"],
            allow_duplicates=False,
            value_type=str,
            validating_function=validate_is_url_path,
        ),
        ListValueOption(
            name="registration_url_paths",
            description=(
                "List of available URL paths for agents to submit data to when "
                "registering with the listener."
            ),
            required=True,
            default_value=["/register"],
            value_type=str,
            validating_function=validate_is_url_path,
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
    validating_function = _validate_all_url_endpoints_unique

    def resolve_listener_endpoint(self, parameters: JSONObject) -> str:
        return f"http://{parameters['local_host']}:{parameters['local_port']}"
