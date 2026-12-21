import socket

import pytest
from pydantic import SecretStr

from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerRequestError
from consortium.harness.server_version import fetch_server_version
from consortium.harness.session import ServerSession
from tests.harness_tests.fakes import FakeConsortiumServer, running_server

pytestmark = pytest.mark.anyio


async def test_formats_server_version_and_codename_through_langgraph():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        async with ServerSession(server=server) as session:
            assert await fetch_server_version(session=session) == "0.1.0a1 (Raiden)"


async def test_invalid_credentials_are_reported_without_the_password():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake, password="wrong-password") as server:
        async with ServerSession(server=server) as session:
            with pytest.raises(ServerRequestError) as raised:
                await fetch_server_version(session=session)

    assert "Could not get the server version:" in str(raised.value)
    assert "wrong-password" not in str(raised.value)


async def test_connection_failure_is_reported_without_the_password():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    server = ServerConfig(
        remote_host="127.0.0.1",
        remote_port=sock.getsockname()[1],
        username="admin",
        password=SecretStr("hunter2"),
    )
    try:
        async with ServerSession(server=server) as session:
            with pytest.raises(ServerRequestError) as raised:
                await fetch_server_version(session=session)
    finally:
        sock.close()

    assert "Could not get the server version:" in str(raised.value)
    assert "hunter2" not in str(raised.value)
