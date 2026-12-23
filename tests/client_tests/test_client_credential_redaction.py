from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
from loguru import logger
from pydantic import SecretStr

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.repository_models import AssetModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.rest import RestAPI
from consortium.cli.main import run
from consortium.client import start_client
from consortium.client.client_session import ClientSession
from consortium.client.models.client_models import ClientConfig
from consortium.client.models.logging_models import LoggingConfigModel
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio


@pytest.fixture
def captured_debug_logs():
    messages: list[str] = []
    sink_id = logger.add(lambda msg: messages.append(str(msg)), level="DEBUG")
    try:
        logger.enable("consortium.api")
        yield messages
    finally:
        logger.disable("consortium.api")
        logger.remove(sink_id)


def _make_transport(monkeypatch):
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = 42
    response.json = AsyncMock(return_value={})
    response.__aenter__.return_value = response

    session = Mock(closed=False)
    session.headers = {}

    async def close():
        session.closed = True

    session.close = AsyncMock(side_effect=close)
    session.request.return_value = response
    monkeypatch.setattr(aiohttp, "ClientSession", Mock(return_value=session))

    config = ClientConfig(
        username="alice",
        password="super-secret-password",
        remote_host="localhost",
        remote_port=9999,
    )
    client_session = ClientSession(
        username=config.username,
        password=config.password,
        remote_host=config.remote_host,
        remote_port=config.remote_port,
        use_tls=config.use_tls,
        tls_ca_file=config.tls_ca_file,
    )
    return client_session.rest_api, session, response


@pytest.mark.parametrize(
    "password", ["super-secret-password", SecretStr("super-secret-password")]
)
def test_stored_passwords_are_masked(password):
    secret = "super-secret-password"
    config = ClientConfig(
        username="alice",
        password=password,
        remote_host="localhost",
        remote_port=9999,
    )
    rest_api = RestAPI(
        username="alice",
        password=secret,
        remote_host="localhost",
        remote_port=9999,
    )
    client_session = ClientSession(
        username="alice",
        password=config.password,
        remote_host="localhost",
        remote_port=9999,
        use_tls=False,
        tls_ca_file=None,
    )

    for obj in (rest_api, config, client_session):
        rendered = repr(obj)
        assert secret not in rendered
        assert "alice" in rendered
        assert "password=SecretStr('**********')" in rendered
        assert isinstance(obj.password, SecretStr)
        assert secret not in str(obj.password)
        assert secret not in repr(obj.password)
        assert obj.password.get_secret_value() == secret

    assert secret not in repr(config.model_dump())
    assert secret not in config.model_dump_json()
    assert client_session.rest_api.password.get_secret_value() == secret


async def test_debug_logs_omit_response_bodies_and_credentials(
    monkeypatch, captured_debug_logs
):
    api, session, response = _make_transport(monkeypatch=monkeypatch)

    response.json.return_value = {
        "token_type": "bearer",
        "access_token": "live-jwt-secret",
    }
    await api.connect()
    assert session.request.call_args.kwargs["data"] == {
        "username": "alice",
        "password": "super-secret-password",
    }

    response.json.return_value = {
        "ticket": "single-use-ticket-secret",
        "time_to_live_seconds": 30,
    }
    await api.issue_websocket_ticket()

    accounts = [wire_payload(UserAccountModel, username="admin")]
    response.json.return_value = accounts
    assert await api.get_all_user_accounts() == [
        UserAccountModel.model_validate(account) for account in accounts
    ]

    assets = [wire_payload(AssetModel, name="arbitrary-response-body")]
    response.json.return_value = assets
    assert await api.get_all_assets() == [AssetModel.model_validate(assets[0])]

    combined = "\n".join(captured_debug_logs)
    assert "POST" in combined
    assert "/login" in combined
    assert "/ws/ticket" in combined
    assert "/user-accounts/all" in combined
    assert "200 OK 42" in combined
    assert "ms" in combined
    assert "super-secret-password" not in combined
    assert "live-jwt-secret" not in combined
    assert "single-use-ticket-secret" not in combined
    assert "arbitrary-response-body" not in combined


@pytest.mark.parametrize("structured_error", [False, True])
async def test_validation_error_inputs_are_not_logged(
    monkeypatch, captured_debug_logs, structured_error
):
    api, _session, response = _make_transport(monkeypatch=monkeypatch)
    response.json.return_value = {
        "token_type": "bearer",
        "access_token": "live-jwt-secret",
    }
    await api.connect()
    response.status = 422
    response.reason = "Unprocessable Entity"
    detail = {
        "validation_errors": [
            {
                "type": "string_type",
                "loc": ["body", "password", "old_password"],
                "msg": "Input should be a valid string",
                "input": ["rejected-password-secret"],
            }
        ]
    }
    body = (
        {
            "error": {
                "code": "UNPROCESSABLE_ENTITY_ERROR",
                "message": "Validation failed",
                "detail": detail,
            }
        }
        if structured_error
        else detail
    )
    response.json.return_value = body

    with pytest.raises(RestAPIOperationError) as exc_info:
        await api.update_own_user_account(old_password="old", new_password="new")

    assert exc_info.value.detail == (
        detail if structured_error else {"response_body": body}
    )

    combined = "\n".join(captured_debug_logs)
    assert "PATCH" in combined
    assert "/user-accounts/me" in combined
    assert "422" in combined
    assert "rejected-password-secret" not in combined
    assert "validation_errors" not in combined


def test_start_client_unhandled_exception_hides_locals(monkeypatch):
    config = ClientConfig(
        username="alice",
        password="super-secret-password",
        remote_host="localhost",
        remote_port=9999,
    )
    logging_config = LoggingConfigModel(level="INFO", log_file=None)

    class _ExplodingClient:
        def __init__(self, client_config):
            self._client_config = client_config

        async def run(self):
            raise RuntimeError("boom")

    print_exception = Mock()
    monkeypatch.setattr(start_client, "load_client_config", Mock(return_value=config))
    monkeypatch.setattr(
        start_client, "load_client_logging_config", Mock(return_value=logging_config)
    )
    monkeypatch.setattr(start_client, "get_client_release", Mock())
    monkeypatch.setattr(start_client, "Client", _ExplodingClient)
    monkeypatch.setattr(start_client.console, "print_exception", print_exception)
    monkeypatch.setattr(start_client, "print_error", Mock())
    monkeypatch.setattr(start_client, "print_info", Mock())
    monkeypatch.setattr(start_client.logger, "remove", Mock())
    monkeypatch.setattr(start_client.logger, "level", Mock())
    monkeypatch.setattr(start_client.logger, "add", Mock())
    monkeypatch.setattr(start_client.logger, "enable", Mock())

    with pytest.raises(SystemExit) as exc_info:
        run(argv=["client"])

    assert exc_info.value.code == 1
    print_exception.assert_called_once_with(show_locals=False)
