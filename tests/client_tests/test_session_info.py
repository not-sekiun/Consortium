import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console

from consortium.client.utils import client_session_command_utils as session_utils

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    ("released", "expected"),
    [
        (None, "v0.1.0a1 (Test) (release date unknown)"),
        ("2026-11-25T00:00:00+00:00", "v0.1.0a1 (Test) released 2026-11-25 00:00:00"),
    ],
)
async def test_session_info_handles_unknown_and_known_release_dates(
    monkeypatch, capsys, released, expected
):
    session = SimpleNamespace(
        client_session_id=uuid.uuid4(),
        name="Local session",
        description="",
        username="user",
        password="secret",
        remote_host="localhost",
        remote_port=9999,
        connected=True,
        datetime_connected=datetime(2026, 11, 25, tzinfo=UTC),
        rest_api=SimpleNamespace(
            get_own_user_info=AsyncMock(return_value={"role": "ADMIN"}),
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

    await session_utils.display_client_session_info(session.client_session_id, False)

    output = capsys.readouterr().out
    assert expected in output
    assert "secret" not in output
