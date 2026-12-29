"""Prepares the demo server for a recording. record.py runs it in the server's container.

seed.py listener             create and start a listener
seed.py payload <path>       do that, then build an agent for it and save it to <path>
seed.py built <path>         wait for the demo itself to build an agent and save it to <path>
seed.py agent                wait for the agent to check in and name it web-01
seed.py resources            write a resource file that sets up a listener
"""

import asyncio
import pathlib
import sys
import time

sys.path.insert(0, "/consortium")

from consortium.api.rest import RestAPI

LISTENER_PORT = 8080
RESOURCE_FILE = pathlib.Path("/consortium/setup.txt")


def default_options(template) -> dict:
    return {
        name: option.default_value
        for name, option in template.options.items()
        if option.default_value is not None
    }


async def wait_for(fetch, description: str):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if found := await fetch():
            return found[0]
        await asyncio.sleep(0.2)
    raise TimeoutError(f"Timed out waiting for {description}")


async def _http_listener_template(api: RestAPI):
    return next(
        template
        for template in await api.get_all_listener_templates()
        if template.label == "consortium.listeners.http_consortium"
    )


async def create_listener(api: RestAPI) -> None:
    template = await _http_listener_template(api)
    listener = await api.create_listener(
        listener_template_id=str(template.listener_template_id),
        options=default_options(template) | {"local_port": LISTENER_PORT},
        name="Edge HTTP listener",
    )
    await api.start_listener(listener_id=str(listener.listener_id))


async def build_payload(api: RestAPI) -> None:
    template = next(
        template
        for template in await api.get_all_agent_templates()
        if template.label == "consortium.agents.eula_python"
    )
    generator = await api.create_agent_generator(
        agent_template_id=str(template.agent_template_id),
        # A short check-in interval, so that the recordings do not wait for the agent.
        options=default_options(template)
        | {"remote_host": "c2", "remote_port": LISTENER_PORT, "sleep_time": 0.3},
        name="Web server build",
    )
    await api.start_agent_generator(
        agent_generator_id=str(generator.agent_generator_id)
    )


async def save_payload(api: RestAPI, path: pathlib.Path) -> None:
    payload = await wait_for(fetch=api.get_all_payloads, description="the payload")
    with path.open("wb") as file:
        async for chunk in api.download_payload(resource_id=str(payload.resource_id)):
            file.write(chunk)


async def name_agent(api: RestAPI) -> None:
    agent = await wait_for(fetch=api.get_all_agents, description="the agent")
    await api.update_agent(agent_id=str(agent.agent_id), name="web-01")


# The IDs of templates change with every start of the server.
async def write_resource_file(api: RestAPI) -> None:
    template = await _http_listener_template(api)
    RESOURCE_FILE.write_text(
        "# Stand up a listener\n"
        "listeners\n"
        f"use {template.listener_template_id}\n"
        f"set local_port {LISTENER_PORT}\n"
        'create -n "Edge HTTP listener"\n'
        "listeners\n"
    )


async def main() -> None:
    async with RestAPI(
        username="admin", password="admin", remote_host="127.0.0.1", remote_port=9999
    ) as api:
        match sys.argv[1:]:
            case ["listener"]:
                await create_listener(api=api)
            case ["payload", path]:
                await create_listener(api=api)
                await build_payload(api=api)
                await save_payload(api=api, path=pathlib.Path(path))
            case ["built", path]:
                await save_payload(api=api, path=pathlib.Path(path))
            case ["agent"]:
                await name_agent(api=api)
            case ["resources"]:
                await write_resource_file(api=api)
            case _:
                sys.exit(__doc__)


asyncio.run(main())
