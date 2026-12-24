import asyncio
import hashlib
import json
import os
import pathlib
import sys
import tempfile

import grpc

from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)

TEMPLATE = pb2.RegisterTemplate(
    request_id="1",
    label="throwaway.agents.py_hello",
    name="Python hello world",
    description="Compiles a hello world that prints the options it was built with.",
    version="0.1.0",
    compatible_framework_version=">=0.1.0a1",
    authors=["throwaway"],
    agent_type="eula_multi",
    options=[
        pb2.OptionSpec(
            name="greeting",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(string_value="Hello, world"),
                constraints=pb2.PrimitiveConstraints(
                    value_type=pb2.VALUE_TYPE_STRING, maximum_length=64
                ),
            ),
        ),
        pb2.OptionSpec(
            name="count",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(integer_value=3),
                constraints=pb2.PrimitiveConstraints(
                    value_type=pb2.VALUE_TYPE_INTEGER, greater_than=0, less_than=100
                ),
            ),
        ),
    ],
    build_steps=[pb2.BuildStepSpec(name="compile"), pb2.BuildStepSpec(name="upload")],
)

PROGRAM = """package main

import "fmt"

func main() {
	for range %d {
		fmt.Println(%s)
	}
}
"""


class Provider:
    def __init__(self, channel):
        self.bridge = pb2_grpc.GeneratorBridgeStub(channel)
        self.stream = pb2_grpc.ProviderControlStub(channel).Connect()
        self.sending = asyncio.Lock()  # A stream allows one sender at a time.
        self.builds = {}

    async def send(self, **event):
        async with self.sending:
            await self.stream.write(pb2.ProviderEvent(**event))

    async def run(self):
        await self.send(
            hello=pb2.ProviderHello(provider_name="py-hello", protocol_version="1.0")
        )
        # Leaving the group, as a lost connection does, ends the builds in it.
        async with asyncio.TaskGroup() as tasks:
            async for command in self.stream:
                match command.WhichOneof("payload"):
                    case "welcome":
                        self.session_id = command.welcome.session_id
                        every = command.welcome.heartbeat_timeout_seconds / 3
                        tasks.create_task(self.heartbeat(every))
                        await self.send(register_template=TEMPLATE)
                    case "registration_result":
                        print(command.registration_result or "registered", flush=True)
                    case "start_build":
                        start = command.start_build
                        ack = pb2.StartBuildAck(build_id=start.build_id, accepted=True)
                        await self.send(start_build_ack=ack)
                        task = tasks.create_task(self.build(start))
                        self.builds[start.build_id] = task
                    case "stop_build":
                        build_id = command.stop_build.build_id
                        ack = pb2.StopBuildAck(build_id=build_id, accepted=True)
                        await self.send(stop_build_ack=ack)
                        self.end_build(build_id)
                    case "cancel_build":
                        self.end_build(command.cancel_build.build_id)
            raise ConnectionError("The server closed the connection.")

    def end_build(self, build_id):
        if build_id in self.builds:
            self.builds[build_id].cancel()

    async def heartbeat(self, every):
        while True:
            await asyncio.sleep(every)
            await self.send(heartbeat=pb2.Heartbeat())

    async def build(self, start):
        finished = pb2.BuildFinished(build_id=start.build_id, success=True)
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
                await self.step(start, "compile", pb2.BUILD_STEP_STATE_RUNNING)
                program = await self.compile(start, pathlib.Path(directory))
                await self.step(start, "compile", pb2.BUILD_STEP_STATE_COMPLETED)
                await self.step(start, "upload", pb2.BUILD_STEP_STATE_RUNNING)
                await self.bridge.UploadPayload(self.upload(start, program))
                await self.step(start, "upload", pb2.BUILD_STEP_STATE_COMPLETED)
        except Exception as exc:
            finished.success, finished.error_message = False, str(exc)
        finally:
            del self.builds[start.build_id]
        await self.send(build_finished=finished)

    async def step(self, start, name, state):
        await self.send(
            build_step_update=pb2.BuildStepUpdate(
                build_id=start.build_id, step_name=name, state=state
            )
        )

    async def compile(self, start, directory):
        count = start.parameters["count"].primitive.integer_value
        greeting = start.parameters["greeting"].primitive.string_value
        source, program = directory / "main.go", directory / "hello.exe"
        source.write_text(
            PROGRAM % (count, json.dumps(greeting, ensure_ascii=False)),
            encoding="utf-8",
        )
        process = await asyncio.create_subprocess_exec(
            "go",
            "build",
            "-o",
            program,
            source,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "GOOS": "windows", "CGO_ENABLED": "0"},
        )
        try:
            _, errors = await process.communicate()
        except asyncio.CancelledError:
            process.kill()
            raise
        if process.returncode:
            raise RuntimeError(errors.decode())
        return program.read_bytes()

    async def upload(self, start, content):
        yield pb2.UploadPayloadRequest(
            header=pb2.UploadPayloadHeader(
                session_id=self.session_id,
                build_id=start.build_id,
                payload_id=start.payload_id,
                name="hello.exe",
                sha256_hex=hashlib.sha256(content).hexdigest(),
            )
        )
        for offset in range(0, len(content), 64 * 1024):
            yield pb2.UploadPayloadRequest(chunk=content[offset : offset + 64 * 1024])


async def main():
    while True:
        try:
            async with grpc.aio.insecure_channel(sys.argv[1]) as channel:
                await Provider(channel).run()
        except* (grpc.aio.AioRpcError, ConnectionError) as errors:
            print("disconnected:", *errors.exceptions, flush=True)
        await asyncio.sleep(1)


asyncio.run(main())
