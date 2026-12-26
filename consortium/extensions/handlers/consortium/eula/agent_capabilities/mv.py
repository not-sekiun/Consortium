from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.options import SingleValueOption


class MvCapability(BaseAgentCapability):
    name = "mv"
    description = "Move or rename files and directories on the agent."
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="source",
            description="The source path to move files or directories from.",
            value_type=str,
        ),
        SingleValueOption(
            name="destination",
            description="The destination path for the moved files or directories.",
            value_type=str,
        ),
        SingleValueOption(
            name="expand",
            description=(
                "Whether to expand environment variables in the source and destination "
                "paths."
            ),
            value_type=bool,
            required=False,
            default_value=True,
        ),
    }
    mitre_attack_techniques = {"T1083"}
    opsec_level = OpSec.MODERATE(
        reason=(
            "Modifies filesystem paths by moving or renaming files and directories "
            "on disk."
        )
    )
