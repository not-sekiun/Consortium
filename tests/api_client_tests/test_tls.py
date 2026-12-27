import asyncio
from collections.abc import AsyncIterator

import pytest

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.events import WebsocketsEventsAPI
from consortium.api.exceptions import (
    RestAPITLSError,
    WebsocketsAPIFailedToConnectError,
)
from consortium.api.models.enums import EventType
from consortium.api.rest import RestAPI
from consortium.framework.channels import ChannelDirection, ChannelSpec
from tests.api_client_tests.conftest import serve_app
from tests.tls_helpers import TLS_CERTIFICATE, TLS_KEY

pytestmark = pytest.mark.anyio


@pytest.fixture
async def tls_server_port(app) -> AsyncIterator[int]:
    async with serve_app(
        app=app, ssl_keyfile=TLS_KEY, ssl_certfile=TLS_CERTIFICATE
    ) as port:
        yield port


def _rest_api(port: int, use_tls: bool, tls_ca_file: str | None) -> RestAPI:
    return RestAPI(
        username="admin",
        password="admin",
        remote_host="127.0.0.1",
        remote_port=port,
        use_tls=use_tls,
        tls_ca_file=tls_ca_file,
    )


async def test_every_transport_connects_over_tls(app, tls_server_port):
    channel = app.state.services.channels_service.open(
        spec=ChannelSpec(name="test", direction=ChannelDirection.BIDIRECTIONAL),
        data={},
    )
    async with (
        _rest_api(
            port=tls_server_port, use_tls=True, tls_ca_file=TLS_CERTIFICATE
        ) as rest_api,
        WebsocketsEventsAPI(rest_api=rest_api) as events_api,
        WebsocketsChannelAPI(
            rest_api=rest_api, channel_id=channel.channel_id
        ) as channel_api,
    ):
        assert (await rest_api.get_own_user_info()).username == "admin"
        assert set(await events_api.get_all_events()) == set(EventType)
        await channel_api.send(b"to the server")
        assert await asyncio.wait_for(channel.get(), timeout=5) == b"to the server"
        await channel.put(b"to the client")
        await channel.close()
        assert await channel_api.receive() == b"to the client"
        assert await channel_api.receive() is None


async def test_an_untrusted_certificate_is_refused_by_both_transports(tls_server_port):
    with pytest.raises(RestAPITLSError):
        await _rest_api(port=tls_server_port, use_tls=True, tls_ca_file=None).connect()

    events_api = WebsocketsEventsAPI(
        remote_host="127.0.0.1", remote_port=tls_server_port, use_tls=True
    )
    async with _rest_api(
        port=tls_server_port, use_tls=True, tls_ca_file=TLS_CERTIFICATE
    ) as rest_api:
        with pytest.raises(WebsocketsAPIFailedToConnectError):
            await events_api.connect(rest_api=rest_api)
    assert not events_api.connected


async def test_a_server_without_tls_is_refused_rather_than_fallen_back_to(server_port):
    rest_api = _rest_api(port=server_port, use_tls=True, tls_ca_file=TLS_CERTIFICATE)
    with pytest.raises(RestAPITLSError):
        await rest_api.connect()
    assert not rest_api.logged_in


@pytest.mark.parametrize(
    ("use_tls", "ca_file"),
    [
        (True, "missing.pem"),
        (True, "not_a_certificate.pem"),
        # Sending the password unencrypted would be worse than failing.
        (False, "not_a_certificate.pem"),
    ],
)
async def test_unusable_tls_settings_fail_before_anything_is_sent(
    tmp_path, use_tls, ca_file
):
    (tmp_path / "not_a_certificate.pem").write_text("text", encoding="utf-8")
    connections = []
    listener = await asyncio.start_server(
        lambda reader, writer: connections.append(writer), "127.0.0.1", 0
    )
    async with listener:
        rest_api = _rest_api(
            port=listener.sockets[0].getsockname()[1],
            use_tls=use_tls,
            tls_ca_file=str(tmp_path / ca_file),
        )
        with pytest.raises(RestAPITLSError):
            await rest_api.connect()

    assert connections == []
