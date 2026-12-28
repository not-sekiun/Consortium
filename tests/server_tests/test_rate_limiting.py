import httpx2
import pytest

from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    ExtensionsConfigModel,
    ServerConfigModel,
)
from consortium.server.server import Server
from consortium.server.server_services import build_server_services

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


# The servers of one process count together, so each case has an address of its own.
@pytest.mark.parametrize(
    ("rate_limiting", "address", "last_login", "last_ticket"),
    [(True, "192.0.2.1", 401, 429), (False, "192.0.2.2", 200, 200)],
)
async def test_logins_and_websocket_tickets_are_limited_unless_turned_off(
    tmp_path, rate_limiting, address, last_login, last_ticket
):
    server = Server(
        services=build_server_services(
            server_config=ServerConfigModel(
                extensions=ExtensionsConfigModel(disabled_types="all"),
                rate_limiting=rate_limiting,
            ),
            logging_config=LoggingConfigModel(),
            log_color=False,
            server_data_directory=tmp_path,
        )
    )
    transport = httpx2.ASGITransport(app=server._prepare_app(), client=(address, 1234))
    try:
        await server._server_startup_procedure()
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            logins = [
                await client.post(
                    "/api/login", data={"username": "admin", "password": "admin"}
                )
                for _ in range(6)
            ]
            token = logins[0].json()["access_token"]
            tickets = [
                await client.post(
                    "/api/ws/tickets", headers={"Authorization": f"Bearer {token}"}
                )
                for _ in range(21)
            ]
    finally:
        await server._server_shutdown_procedure()

    assert [login.status_code for login in logins] == [200] * 5 + [last_login]
    assert [ticket.status_code for ticket in tickets] == [200] * 20 + [last_ticket]
