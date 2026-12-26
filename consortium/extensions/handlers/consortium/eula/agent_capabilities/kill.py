from consortium.framework.agents import BaseAgentCapability, OpSec


class KillCapability(BaseAgentCapability):
    name = "kill"
    description = "Terminate the agent process immediately"
    authors = {"Sekiun (github.com/not-sekiun)"}
    opsec_level = OpSec.LOW(
        reason=(
            "Terminates the implant process via an in-process exit call, producing "
            "standard process termination telemetry."
        )
    )

    async def on_execute(self):
        kill_response = (await self.recv_from_agent()).to_outcome()
        self.agent.mark_as_inactive()
        return kill_response
