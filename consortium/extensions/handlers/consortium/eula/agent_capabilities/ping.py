import asyncio
from datetime import datetime

from consortium.framework.agents import (
    BaseAgentCapability,
    Failure,
    OpSec,
)
from consortium.framework.options import SingleValueOption


class PingCapability(BaseAgentCapability):
    name = "ping"
    description = "Ping the agent to check responsiveness and measure latency"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="timeout",
            description="Time in seconds to wait for a response before timing out.",
            required=False,
            default_value=5.0,
            value_type=float,
            greater_than=0,
        ),
        SingleValueOption(
            name="iterations",
            description="How many ping iterations to attempt.",
            required=False,
            default_value=1,
            value_type=int,
            greater_than=0,
        ),
    }
    opsec_level = OpSec.SILENT(
        reason=(
            "Exchanges lightweight ping/pong messages over the existing C2 channel "
            "without invoking host APIs."
        )
    )

    async def on_execute(self):
        def format_latency(seconds: float) -> str:
            return (
                "<1ms"
                if seconds < 0.001
                else f"{seconds * 1000:.0f}ms"
                if seconds < 1
                else f"{seconds:.0f}s"
            )

        # Get ready message first from next agent check in before measuring latency
        ready = await self.recv_from_agent()
        if not ready.success:
            return Failure(task_output_message=ready)

        received = 0
        timed_out = 0
        latencies = []
        for ping_sequence in range(self.task_launch_message.arguments["iterations"]):
            await asyncio.sleep(1)
            started = datetime.now()
            await self.event_logger.info(f"Sending ping {ping_sequence}...")
            try:
                await self.send_to_agent(data={"sequence": ping_sequence})

                timeout = self.task_launch_message.arguments["timeout"]
                while True:
                    # Derive the time left to wait from the original configured timeout
                    # and the total time elapsed since this ping was sent, clamped to a
                    # floor of 0. Discarding stale pongs must not push the deadline out
                    # past the configured timeout, so the remaining time is always
                    # recomputed from the fixed deadline rather than decremented.
                    remaining_timeout = max(
                        0, timeout - (datetime.now() - started).total_seconds()
                    )
                    pong = await self.recv_from_agent(timeout=remaining_timeout)
                    if not pong.success:
                        return Failure(task_output_message=pong)
                    pong_sequence = pong.data.get("sequence")
                    if pong_sequence == ping_sequence:
                        delta = datetime.now() - started
                        latencies.append(delta)
                        latency_str = format_latency(delta.total_seconds())
                        await self.event_logger.success(
                            message=f"Received pong {pong_sequence}. Latency: {latency_str}"
                        )
                        received += 1
                        break
                    # We received a late or malformed pong response; discard it and keep
                    # waiting for our current pong response until the original deadline
                    # elapses.
            except TimeoutError:
                latency_str = format_latency((datetime.now() - started).total_seconds())
                await self.event_logger.failure(
                    message=f"Ping {ping_sequence} timed out after {latency_str}"
                )
                timed_out += 1

        total = received + timed_out
        summary = (
            f"Ping complete: {total} sent, {received} received, {timed_out} timed out."
        )
        if latencies:
            avg_latency = sum(latency.total_seconds() for latency in latencies) / len(
                latencies
            )
            avg_latency_str = format_latency(seconds=avg_latency)
            summary += f" Average latency: {avg_latency_str}"
        await self.event_logger.info(message=summary)
