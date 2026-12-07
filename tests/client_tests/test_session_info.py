import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr
from rich.console import Console

from consortium.client.exceptions.rest_api_exceptions import (
    RestAPIConnectionError,
    RestAPIOperationError,
    RestAPIProtocolError,
)
from consortium.client.utils import client_session_command_utils as session_utils

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("show_password", [False, True])
@pytest.mark.parametrize(
    ("released", "expected"),
    [
        (None, "v0.1.0a1 (Test) (release date unknown)"),
        ("2026-11-25T00:00:00+00:00", "v0.1.0a1 (Test) released 2026-11-25 00:00:00"),
    ],
)
async def test_session_info_handles_unknown_and_known_release_dates(
    monkeypatch, capsys, show_password, released, expected
):
    session = SimpleNamespace(
        client_session_id=uuid.uuid4(),
        name="Local session",
        description="",
        username="user",
        password=SecretStr("secret"),
        remote_host="localhost",
        remote_port=9999,
        connected=True,
        datetime_connected=datetime(2026, 11, 25, tzinfo=UTC),
        rest_api=SimpleNamespace(
            get_own_user_info=AsyncMock(return_value={"role": {"name": "ADMIN"}}),
            get_server_release=AsyncMock(
                return_value={
                    "version": "0.1.0a1",
                    "codename": "Test",
                    "datetime_released": released,
                }
            ),
        ),
    )
    monkeypatch.setattr(
        session_utils,
        "client_sessions_service",
        SimpleNamespace(
            get_client_session_by_client_session_id=Mock(return_value=session)
        ),
    )
    monkeypatch.setattr(session_utils, "console", Console(width=160))

    await session_utils.display_client_session_info(
        client_session_id=session.client_session_id,
        show_password=show_password,
    )

    output = capsys.readouterr().out
    assert expected in output
    assert ("secret" in output) is show_password


@pytest.mark.parametrize(
    ("error", "expected_detail"),
    [
        (
            RestAPIOperationError(401, "UNAUTHORIZED", "Revoked", {"field": "token"}),
            {"field": "token"},
        ),
        (RestAPIConnectionError("GET", "http://localhost:9999/api/users/me"), None),
        (
            RestAPIProtocolError(
                "GET", "http://localhost:9999/api/users/me", 200, "Invalid JSON"
            ),
            None,
        ),
    ],
)
async def test_session_info_reports_rest_errors_without_propagating(
    monkeypatch, error, expected_detail
):
    session = SimpleNamespace(
        client_session_id=uuid.uuid4(),
        rest_api=SimpleNamespace(
            get_own_user_info=AsyncMock(side_effect=error),
            get_server_release=AsyncMock(),
        ),
    )
    monkeypatch.setattr(
        session_utils,
        "client_sessions_service",
        SimpleNamespace(
            get_client_session_by_client_session_id=Mock(return_value=session)
        ),
    )
    print_error = Mock()
    print_error_detail = Mock()
    monkeypatch.setattr(session_utils, "print_error", print_error)
    monkeypatch.setattr(session_utils, "print_error_detail", print_error_detail)

    await session_utils.display_client_session_info(session.client_session_id, False)

    assert print_error.call_args.kwargs["exc"] is error
    if expected_detail is not None:
        print_error_detail.assert_called_once_with(expected_detail)
    else:
        print_error_detail.assert_not_called()
