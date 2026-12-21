from consortium.framework.agents import BaseAgentCapability, OpSec


class PwdCapability(BaseAgentCapability):
    name = "pwd"
    description = "Print the current working directory"
    authors = {"Sekiun (github.com/not-sekiun)"}
    mitre_attack_techniques = {"T1083"}
    opsec_level = OpSec.LOW(
        reason=(
            "Queries the implant process's current working directory via an "
            "in-process native API call."
        )
    )
