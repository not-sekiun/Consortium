from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.options import SingleValueOption


class HeadCapability(BaseAgentCapability):
    name = "head"
    description = "Display the first lines of a file"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="path",
            description="Path to the file to display the first lines of.",
            required=True,
            value_type=str,
        ),
        SingleValueOption(
            name="lines",
            description="Number of lines to display from the beginning of the file.",
            required=False,
            value_type=int,
            default_value=10,
            greater_than_or_equal_to=0,
        ),
        SingleValueOption(
            name="expand",
            description=(
                "Whether to expand environment variables in the provided path."
            ),
            required=False,
            value_type=bool,
            default_value=True,
        ),
    }
    mitre_attack_techniques = {"T1005"}
    opsec_level = OpSec.LOW(
        reason=(
            "Reads file contents in-process via native filesystem APIs; reading "
            "sensitive paths may attract additional scrutiny."
        )
    )
