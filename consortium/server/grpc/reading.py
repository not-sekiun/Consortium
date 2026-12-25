import asyncio

import grpc


# The next message of a stream, or `grpc.aio.EOF`. `abort` raises, which ends the call.
async def read_message(context: grpc.aio.ServicerContext, timeout_seconds: float):
    try:
        async with asyncio.timeout(timeout_seconds):
            return await context.read()
    except TimeoutError:
        await context.abort(
            grpc.StatusCode.DEADLINE_EXCEEDED,
            f"Nothing was received for {timeout_seconds:g} seconds.",
        )
