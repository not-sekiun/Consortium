from consortium.framework.agents import BaseAgentCapability, OpSec, SupportedOS
from consortium.framework.options import SingleValueOption


class OpenCapability(BaseAgentCapability):
    name = "open"
    description = "Open a file, directory, or URL with the system default application"
    authors = {"Sekiun (github.com/not-sekiun)"}
    supported_oses = SupportedOS.DESKTOP
    options = {
        SingleValueOption(
            name="path",
            description="Path or URL to open with the system default application.",
            required=True,
            value_type=str,
        )
    }
    opsec_level = OpSec.HIGH(
        reason=(
            "Launches an external GUI application or system handler process via "
            "the OS shell, generating visible user activity and process creation "
            "telemetry."
        )
    )
