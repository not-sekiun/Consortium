# Contract tests for the typed `consortium.api` transports. They run against the real
# server app served over loopback by uvicorn (aiohttp and websockets have no in-process
# ASGI transport), so every response goes through the same routes, serialisation and
# models as in production.

import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest
import uvicorn
from pydantic import SecretStr

from consortium.api.rest import RestAPI
from tests.api_tests.conftest import (  # noqa: F401 (fixtures)
    anyio_backend,
    app,
    disable_rate_limiters,
    load_mock_agent_profiles,
    load_mock_listener_profiles,
    logging_config,
    services,
)


@pytest.fixture(scope="session")
async def server_port(app) -> AsyncIterator[int]:  # noqa: F811
    # The app's lifespan already ran in the `app` fixture.
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, lifespan="off", log_level="warning"
    )
    server = uvicorn.Server(config)
    serve = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.01)
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        await serve


@contextlib.asynccontextmanager
async def rest_api_as(port: int, username: str) -> AsyncIterator[RestAPI]:
    rest_api = RestAPI(
        username=username,
        password=SecretStr(username),
        remote_host="127.0.0.1",
        remote_port=port,
    )
    await rest_api.connect()
    try:
        yield rest_api
    finally:
        await rest_api.disconnect()


@pytest.fixture
async def admin_api(server_port) -> AsyncIterator[RestAPI]:
    async with rest_api_as(server_port, "admin") as rest_api:
        yield rest_api
