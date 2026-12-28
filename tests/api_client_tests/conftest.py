# Contract tests for the typed `consortium.api` transports. They run against the real
# server app served over loopback by uvicorn (aiohttp and websockets have no in-process
# ASGI transport), so every response goes through the same routes, serialisation and
# models as in production.

import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest
import uvicorn
from fastapi import FastAPI

from consortium.api.rest import RestAPI
from tests.api_tests.conftest import (  # noqa: F401 (fixtures)
    anyio_backend,
    app,
    load_mock_agent_profiles,
    load_mock_listener_profiles,
    logging_config,
    services,
)


@contextlib.asynccontextmanager
async def serve_app(
    app: FastAPI,  # noqa: F811
    ssl_keyfile: str | None = None,
    ssl_certfile: str | None = None,
    ping_seconds: float = 20,
) -> AsyncIterator[int]:
    # The app's lifespan already ran in the `app` fixture.
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        lifespan="off",
        log_level="warning",
        ssl_keyfile=ssl_keyfile,
        ssl_certfile=ssl_certfile,
        ws_ping_interval=ping_seconds,
        ws_ping_timeout=ping_seconds,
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


@pytest.fixture(scope="session")
async def server_port(app) -> AsyncIterator[int]:  # noqa: F811
    async with serve_app(app=app) as port:
        yield port


@contextlib.asynccontextmanager
async def rest_api_as(port: int, username: str) -> AsyncIterator[RestAPI]:
    async with RestAPI(
        username=username,
        password=username,
        remote_host="127.0.0.1",
        remote_port=port,
    ) as rest_api:
        yield rest_api


@pytest.fixture
async def admin_api(server_port) -> AsyncIterator[RestAPI]:
    async with rest_api_as(server_port, "admin") as rest_api:
        yield rest_api
