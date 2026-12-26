from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.options import SingleValueOption


class SleepCapability(BaseAgentCapability):
    name = "sleep"
    description = "Put the agent to sleep for a specified duration"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="duration",
            description="Time in seconds for the agent to sleep.",
            required=True,
            value_type=float,
            greater_than_or_equal_to=0,
        ),
    }
    opsec_level = OpSec.SILENT(
        reason=(
            "Pauses implant execution in memory for the requested duration with no "
            "new host or network telemetry."
        )
    )

    async def on_execute(self):
        sleep_response = (await self.recv_from_agent()).to_outcome()
        self.agent.mark_as_inactive()
        return sleep_response
