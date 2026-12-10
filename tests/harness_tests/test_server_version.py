from unittest.mock import patch

import pytest
from pydantic import SecretStr

from consortium.api.exceptions import (
    InvalidRestAPICredentialsError,
    RestAPIConnectionError,
)
from consortium.api.models.server_models import ReleaseModel
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerRequestError
from consortium.harness.server_version import fetch_server_version

pytestmark = pytest.mark.anyio

_SERVER = ServerConfig(
    remote_host="10.0.0.5",
    remote_port=9999,
    username="admin",
    password=SecretStr("hunter2"),
)


# Stands in for consortium.api.rest.RestAPI and records how it was used.
class _RestAPI:
    instances: list[_RestAPI] = []
    connect_error: Exception | None = None

    def __init__(self, username, password, remote_host, remote_port) -> None:
        self.arguments = (
            username,
            password.get_secret_value(),
            remote_host,
            remote_port,
        )
        self.calls: list[str] = []
        _RestAPI.instances.append(self)

    async def connect(self) -> None:
        self.calls.append("connect")
        if _RestAPI.connect_error is not None:
            raise _RestAPI.connect_error

    async def get_server_release(self) -> ReleaseModel:
        self.calls.append("get_server_release")
        return ReleaseModel(
            version="0.1.0a1", codename="Raiden", datetime_released=None
        )

    async def disconnect(self) -> None:
        self.calls.append("disconnect")


@pytest.fixture(autouse=True)
def rest_api():
    _RestAPI.instances = []
    _RestAPI.connect_error = None
    with patch("consortium.harness.server_version.RestAPI", _RestAPI):
        yield _RestAPI


async def test_logs_in_reads_the_release_and_logs_out(rest_api):
    assert await fetch_server_version(_SERVER) == "0.1.0a1 (Raiden)"

    [api] = rest_api.instances
    assert api.arguments == ("admin", "hunter2", "10.0.0.5", 9999)
    assert api.calls == ["connect", "get_server_release", "disconnect"]


@pytest.mark.parametrize(
    "error",
    [
        RestAPIConnectionError(method="POST", url="http://10.0.0.5:9999/api/login"),
        InvalidRestAPICredentialsError(
            remote_host="10.0.0.5", remote_port=9999, username="admin"
        ),
    ],
)
async def test_server_errors_are_reported_without_the_password(rest_api, error):
    rest_api.connect_error = error

    with pytest.raises(ServerRequestError) as raised:
        await fetch_server_version(_SERVER)

    assert str(raised.value) == f"Could not get the server version: {error}"
    assert "hunter2" not in str(raised.value)
    [api] = rest_api.instances
    assert api.calls == ["connect", "disconnect"]
