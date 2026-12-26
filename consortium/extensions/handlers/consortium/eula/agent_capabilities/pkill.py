from pydantic import JsonValue

from consortium.framework.agents import BaseAgentCapability, OpSec, SupportedOS
from consortium.framework.options import ListValueOption, SingleValueOption
from consortium.framework.signal_exceptions import OptionValueValidationError


def _check_pids_or_name_provided(arguments: dict[str, JsonValue]) -> None:
    """Checks that at least one of 'pids' or 'name' is provided."""
    if not arguments.get("pids") and not arguments.get("name"):
        raise OptionValueValidationError(
            "At least one of 'pids' or 'name' must be provided."
        )


class PkillCapability(BaseAgentCapability):
    name = "pkill"
    description = (
        "Terminate one or more running processes on the agent by PID and/or name"
    )
    authors = {"Sekiun (github.com/not-sekiun)"}
    supported_oses = SupportedOS.DESKTOP
    options = {
        ListValueOption(
            name="pids",
            description="Process IDs (PIDs) of processes to terminate.",
            required=False,
            default_value=[],
            value_type=int,
            greater_than_or_equal_to=1,
        ),
        SingleValueOption(
            name="name",
            description=(
                "Case-insensitive substring matched against running process names "
                "(excludes the agent's own PID). Combined as a union with 'pids' "
                "when both are provided."
            ),
            required=False,
            value_type=str,
            minimum_length=1,
        ),
        SingleValueOption(
            name="force",
            description=(
                "Forcefully terminate target processes (SIGKILL instead of SIGTERM "
                "on Unix; ignored on Windows where TerminateProcess is always used)."
            ),
            required=False,
            value_type=bool,
            default_value=False,
        ),
    }
    validating_function = _check_pids_or_name_provided
    mitre_attack_techniques = {"T1489"}
    opsec_level = OpSec.MODERATE(
        reason=(
            "Terminates processes via native OS APIs (os.kill on Unix, "
            "OpenProcess/TerminateProcess on Windows), which EDRs may monitor "
            "especially for protected or system processes."
        )
    )
