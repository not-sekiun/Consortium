import asyncio
import json
import sys

import grpc
from aiohttp import MultipartWriter, web

from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)

CHUNK_SIZE = 64 * 1024

# Speaks the protocol of the built-in HTTP listener, so its agents work with this one.
TEMPLATE = pb2.RegisterListenerTemplate(
    request_id="1",
    label="throwaway.listeners.py_http",
    name="Python HTTP listener",
    description="Relays the agents of the built-in HTTP listener over gRPC.",
    version="0.1.0",
    compatible_framework_version=">=0.1.0a1",
    authors=["throwaway"],
    listener_type="http_consortium",
    options=[
        pb2.OptionSpec(
            name="local_host",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(string_value="127.0.0.1"),
                constraints=pb2.PrimitiveConstraints(value_type=pb2.VALUE_TYPE_STRING),
            ),
        ),
        pb2.OptionSpec(
            name="local_port",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(integer_value=1337),
                constraints=pb2.PrimitiveConstraints(
                    value_type=pb2.VALUE_TYPE_INTEGER, greater_than=0, less_than=65536
                ),
            ),
        ),
    ],
)


# One running listener: an HTTP server that passes on what agents send.
class Listener:
    def __init__(self, bridge, run_id):
        self.bridge = bridge
        self.run_id = run_id
        app = web.Application(client_max_size=16 * 1024 * 1024)
        app.add_routes(
            [
                web.post("/register", self.register),
                web.get("/tasks", self.get_task),
                web.post("/results", self.submit_output),
            ]
        )
        self.runner = web.AppRunner(app)

    async def start(self, host, port):
        await self.runner.setup()
        await web.TCPSite(self.runner, host, port).start()

    async def register(self, request):
        message = await request.json()
        message["endpoint"] = message.get("endpoint") or request.remote
        message["remote_ip"] = message.get("remote_ip") or request.remote
        try:
            response = await self.bridge.RegisterAgent(
                pb2.RegisterAgentRequest(
                    run_id=self.run_id, message_json=json.dumps(message).encode()
                )
            )
        except grpc.aio.AioRpcError:
            return web.Response(status=401)
        return web.json_response({"agent_id": response.agent_id})

    async def get_task(self, request):
        try:
            parts = [
                part
                async for part in self.bridge.GetNextTaskMessage(
                    pb2.GetNextTaskMessageRequest(
                        run_id=self.run_id, agent_id=request.headers.get("Cookie", "")
                    )
                )
            ]
        except grpc.aio.AioRpcError:
            return web.Response(status=401)
        if not parts:
            return web.Response(status=204)
        header = parts[0].header
        if not header.HasField("payload"):
            return web.Response(
                body=header.message_json, content_type="application/json"
            )
        with MultipartWriter() as writer:
            writer.append(
                header.message_json, {"Content-Type": "application/json"}
            ).set_content_disposition("form-data", name="json")
            writer.append(
                b"".join(part.chunk for part in parts[1:]),
                {"Content-Type": "application/octet-stream"},
            ).set_content_disposition("form-data", name="payload")
        return web.Response(
            body=writer,
            headers={"Content-Type": f"multipart/mixed; boundary={writer.boundary}"},
        )

    async def submit_output(self, request):
        content = None
        if request.content_type == "application/json":
            message_json = await request.read()
        else:
            async for part in await request.multipart():
                if part.name == "json":
                    message_json = bytes(await part.read())
                else:
                    content = bytes(await part.read())
        try:
            await self.bridge.SubmitTaskOutput(
                self.output(request.headers.get("Cookie", ""), message_json, content)
            )
        except grpc.aio.AioRpcError:
            return web.Response(status=401)
        return web.Response()

    async def output(self, agent_id, message_json, content):
        yield pb2.SubmitTaskOutputRequest(
            header=pb2.SubmitTaskOutputHeader(
                run_id=self.run_id,
                agent_id=agent_id,
                message_json=message_json,
                payload=None if content is None else pb2.AgentPayload(),
            )
        )
        for offset in range(0, len(content or b""), CHUNK_SIZE):
            yield pb2.SubmitTaskOutputRequest(
                chunk=content[offset : offset + CHUNK_SIZE]
            )


class Provider:
    def __init__(self, channel):
        self.bridge = pb2_grpc.ListenerBridgeStub(channel)
        self.stream = pb2_grpc.ProviderControlStub(channel).Connect()
        self.sending = asyncio.Lock()  # A stream allows one sender at a time.
        self.listeners = {}

    async def send(self, **event):
        async with self.sending:
            await self.stream.write(pb2.ProviderEvent(**event))

    async def run(self):
        await self.send(
            hello=pb2.ProviderHello(
                provider_name="py-http-listener", protocol_version="1.0"
            )
        )
        try:
            async with asyncio.TaskGroup() as tasks:
                async for command in self.stream:
                    match command.WhichOneof("payload"):
                        case "welcome":
                            every = command.welcome.heartbeat_timeout_seconds / 3
                            tasks.create_task(self.heartbeat(every))
                            await self.send(register_listener_template=TEMPLATE)
                        case "registration_result":
                            result = command.registration_result
                            print(result.error_message or "registered", flush=True)
                        case "start_listener":
                            await self.start_listener(command.start_listener)
                        case "stop_listener":
                            run_id = command.stop_listener.run_id
                            await self.end_listener(run_id)
                            ack = pb2.StopListenerAck(run_id=run_id, accepted=True)
                            await self.send(stop_listener_ack=ack)
                        case "cancel_listener":
                            await self.end_listener(command.cancel_listener.run_id)
                raise ConnectionError("The server closed the connection.")
        finally:
            for run_id in list(self.listeners):
                await self.end_listener(run_id)

    async def start_listener(self, start):
        host = start.parameters["local_host"].primitive.string_value
        port = start.parameters["local_port"].primitive.integer_value
        listener = Listener(self.bridge, start.run_id)
        ack = pb2.StartListenerAck(run_id=start.run_id, accepted=True)
        try:
            await listener.start(host, port)
            self.listeners[start.run_id] = listener
            ack.endpoint = f"http://{host}:{port}"
        except OSError as exc:
            await listener.runner.cleanup()
            ack.accepted, ack.error_message = False, str(exc)
        await self.send(start_listener_ack=ack)

    async def end_listener(self, run_id):
        if listener := self.listeners.pop(run_id, None):
            await listener.runner.cleanup()

    async def heartbeat(self, every):
        while True:
            await asyncio.sleep(every)
            await self.send(heartbeat=pb2.Heartbeat())


async def main():
    while True:
        try:
            async with grpc.aio.insecure_channel(sys.argv[1]) as channel:
                await Provider(channel).run()
        except* (grpc.aio.AioRpcError, ConnectionError) as errors:
            print("disconnected:", *errors.exceptions, flush=True)
        await asyncio.sleep(1)


asyncio.run(main())
