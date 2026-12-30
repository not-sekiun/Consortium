from pathlib import Path

from consortium.framework.agents import BaseAgentTemplate
from consortium.framework.framework_types import JSONObject, Primitive
from consortium.framework.options import (
    ChoiceValueOption,
    DictionaryValueOption,
    ListValueOption,
    SingleValueOption,
    ToggleableChoicesValueOption,
    validate_is_url_path,
)
from consortium.framework.signal_exceptions import (
    OptionValueValidationError,
)

from .agent_generator import AgentGenerator
from .agent_source.assembler import ALL_CAPABILITIES


def _check_filename_does_not_traverse_directories(filename: str):
    """
    Checks that the filename does not attempt to traverse directories.
    """
    if not filename or filename in (".", "..") or filename != Path(filename).name:
        raise OptionValueValidationError(
            "Filename cannot be empty or traverse directories.",
        )


def _check_all_url_endpoints_unique(
    parameters: JSONObject,
) -> None:
    """
    Checks that the sets of the tasks, results and registration URL paths are mutually
    disjoint.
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
                f"The provided URL path '{element}' is not unique among the the tasks, "
                f"results and registration URL paths.",
            )
        unique_elements.add(element)


def _validate_staging_url_path_prefix(value: Primitive) -> None:
    assert isinstance(value, str)
    validate_is_url_path(value)


def _check_staging_options(parameters: JSONObject) -> None:
    """
    Validates that staging options are compatible with the chosen agent format.
    """
    if not parameters["enable_staging"]:
        return
    if parameters["format"] == "oneliner":
        raise OptionValueValidationError(
            "Cannot enable staging when 'format' is 'oneliner'. Set 'format' to "
            "'script' or 'executable' and use 'staging_format' to choose between "
            "'oneliner' and 'file' output.",
        )
    if (
        parameters["format"] == "executable"
        and parameters["staging_cradle"] == "python"
    ):
        raise OptionValueValidationError(
            "The 'python' staging cradle only supports 'format' set to 'script', "
            "not 'executable'.",
        )


def _validate_agent_template_parameters(parameters: JSONObject) -> None:
    _check_all_url_endpoints_unique(parameters)
    _check_staging_options(parameters)


class AgentTemplate(BaseAgentTemplate):
    label = "consortium.agents.eula_python"
    name = "Consortium Python Eula Agent"
    description = (
        "The canonical Consortium agent, Eula, written in pure python that "
        "communicates over the HTTP transport. This agent supports running on "
        "Python 3.6+ without any external dependencies and can be frozen to an "
        "executable via PyInstaller but does not support cross-compilation."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    agent_generator = AgentGenerator
    agent_type = "eula_multi"
    extension_dependencies = {"consortium.handlers.eula"}
    options = {
        SingleValueOption(
            name="remote_host",
            description="Remote listener host address for the agent to connect back to.",
            value_type=str,
            default_value="127.0.0.1",
            required=False,
        ),
        SingleValueOption(
            name="remote_port",
            description="Remote listener port for the agent to connect back through.",
            default_value=1337,
            value_type=int,
            greater_than_or_equal_to=0,
            less_than_or_equal_to=65535,
            required=False,
        ),
        ListValueOption(
            name="tasks_url_paths",
            description=(
                "List of available URL paths the agent randomly selects from when "
                "requesting tasks."
            ),
            default_value=["/tasks"],
            allow_duplicates=False,
            minimum_elements=1,
            value_type=str,
            required=False,
            validating_function=validate_is_url_path,
        ),
        ListValueOption(
            name="results_url_paths",
            description=(
                "List of available URL paths the agent randomly selects from when "
                "posting task results."
            ),
            default_value=["/results"],
            allow_duplicates=False,
            minimum_elements=1,
            value_type=str,
            required=False,
            validating_function=validate_is_url_path,
        ),
        ListValueOption(
            name="registration_url_paths",
            description=(
                "List of available URL paths the agent randomly selects from when "
                "registering with a listener."
            ),
            default_value=["/register"],
            allow_duplicates=False,
            minimum_elements=1,
            value_type=str,
            required=False,
            validating_function=validate_is_url_path,
        ),
        SingleValueOption(
            name="sleep_time",
            description="Time in seconds to sleep between HTTP requests to the listener.",
            default_value=1.0,
            value_type=float,
            greater_than_or_equal_to=0.0,
            required=False,
        ),
        SingleValueOption(
            name="sleep_time_jitter",
            description=(
                "Random delay variance as a percentage of sleep time. Example: 0.5 "
                "adds +-50% randomness to sleep timing."
            ),
            default_value=0.5,
            value_type=float,
            greater_than_or_equal_to=0.0,
            required=False,
        ),
        ChoiceValueOption(
            name="format",
            description=(
                "Output format of agent: 'script' (Python file), 'executable' "
                "(PyInstaller), or 'oneliner' (single Python command)."
            ),
            default_value="script",
            available_values={"script", "executable", "oneliner"},
            required=False,
        ),
        SingleValueOption(
            name="filename",
            description=(
                "Output filename of agent without extension. Extension is "
                "automatically appended based on format."
            ),
            default_value="agent",
            value_type=str,
            minimum_length=1,
            validating_function=_check_filename_does_not_traverse_directories,
            required=False,
        ),
        DictionaryValueOption(
            name="extra_headers",
            description=(
                "Dictionary of additional HTTP headers to include in each request to "
                "the listener."
            ),
            default_value={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0)",
            },
            value_type=str,
            required=False,
        ),
        SingleValueOption(
            name="minify",
            description=(
                "Whether to minify the agent code when generating the agent. "
                "Minification removes whitespace and comments from the code to reduce "
                "its size."
            ),
            default_value=False,
            value_type=bool,
            required=False,
        ),
        SingleValueOption(
            name="debug",
            description="Whether to generate the agent with debug logging enabled.",
            default_value=False,
            value_type=bool,
            required=False,
        ),
        ToggleableChoicesValueOption(
            name="capabilities",
            description=(
                "Capabilities to compile into the generated agent. Disabled "
                "capabilities are omitted from the generated script and reported "
                "as unloaded on registration."
            ),
            available_values=set(ALL_CAPABILITIES),
            default_value=dict.fromkeys(ALL_CAPABILITIES, True),
            required=False,
        ),
        ChoiceValueOption(
            name="transport",
            description=(
                "Listener transport protocol to use: 'http' (HTTP polling) or "
                "'ws' (WebSocket push)."
            ),
            default_value="http",
            available_values={"http", "ws"},
            required=False,
        ),
        ListValueOption(
            name="ws_url_paths",
            description=(
                "List of URL paths the agent randomly selects from when connecting "
                "to a WebSocket listener (used when transport is 'ws')."
            ),
            default_value=["/ws"],
            allow_duplicates=False,
            minimum_elements=1,
            value_type=str,
            required=False,
            validating_function=validate_is_url_path,
        ),
        SingleValueOption(
            name="enable_staging",
            description=(
                "Whether to register the built agent payload with StagingService and "
                "export a script cradle stager."
            ),
            default_value=False,
            value_type=bool,
            required=False,
        ),
        ChoiceValueOption(
            name="staging_cradle",
            description=(
                "Script cradle language used when staging is enabled: 'bash', "
                "'powershell', 'batch', or 'python'."
            ),
            default_value="python",
            available_values={"bash", "powershell", "batch", "python"},
            required=False,
        ),
        ChoiceValueOption(
            name="staging_format",
            description=(
                "Export format of the staging cradle: 'oneliner' (single command in "
                "a .txt file) or 'file' (standalone script file)."
            ),
            default_value="oneliner",
            available_values={"oneliner", "file"},
            required=False,
        ),
        SingleValueOption(
            name="staging_url_path_prefix",
            description=(
                "URL path prefix under which the staging listener serves stages "
                "(for example, '/stage')."
            ),
            default_value="/stage",
            value_type=str,
            required=False,
            validating_function=_validate_staging_url_path_prefix,
        ),
        SingleValueOption(
            name="staging_key",
            description=(
                "Optional unique stage key to register with StagingService. When "
                "omitted, the generated stage UUID is used in the cradle URL."
            ),
            default_value=None,
            value_type=str,
            minimum_length=1,
            required=False,
        ),
        SingleValueOption(
            name="staging_host",
            description=(
                "Optional host for the staging URL. Defaults to 'remote_host' when "
                "omitted."
            ),
            default_value=None,
            value_type=str,
            minimum_length=1,
            required=False,
        ),
        SingleValueOption(
            name="staging_port",
            description=(
                "Optional port for the staging URL. Defaults to 'remote_port' when "
                "omitted."
            ),
            default_value=None,
            value_type=int,
            greater_than_or_equal_to=0,
            less_than_or_equal_to=65535,
            required=False,
        ),
        SingleValueOption(
            name="staging_max_downloads",
            description=(
                "Optional maximum number of downloads allowed for the registered "
                "stage before it becomes exhausted. Unlimited when omitted."
            ),
            default_value=None,
            value_type=int,
            greater_than=0,
            required=False,
        ),
    }
    compatible_listener_types = {"http_consortium", "ws_consortium"}
    validating_function = _validate_agent_template_parameters
