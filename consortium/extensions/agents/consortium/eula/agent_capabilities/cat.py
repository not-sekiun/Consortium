from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.options import SingleValueOption


class CatCapability(BaseAgentCapability):
    name = "cat"
    description = "Display the contents of a file"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="path",
            description="Path to the file or directory to display.",
            required=True,
            value_type=str,
        )
    }
    mitre_attack_techniques = {"T1005"}
    opsec_level = OpSec.LOW(
        reason=(
            "Reads file contents in-process via native filesystem APIs; reading "
            "sensitive paths may attract additional scrutiny."
        )
    )
