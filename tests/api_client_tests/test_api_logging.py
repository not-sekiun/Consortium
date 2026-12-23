import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_consortium_api_is_silent_by_default_and_logs_when_enabled():
    marker = "---ENABLE-API-LOGGING---"
    script = f"""
import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
from loguru import logger
from pydantic import SecretStr

from consortium.api.rest import RestAPI


async def round_trip() -> None:
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = 42
    response.json = AsyncMock(
        return_value={{"token_type": "bearer", "access_token": "tok"}}
    )
    response.__aenter__.return_value = response

    session = Mock(closed=False)
    session.headers = {{}}
    session.close = AsyncMock()
    session.request.return_value = response
    aiohttp.ClientSession = Mock(return_value=session)

    api = RestAPI(
        username="alice",
        password=SecretStr("secret"),
        remote_host="127.0.0.1",
        remote_port=9999,
    )
    await api.connect()
    await api.disconnect()


async def main() -> None:
    await round_trip()
    print({marker!r}, file=sys.stderr, flush=True)
    logger.enable("consortium.api")
    await round_trip()


asyncio.run(main())
"""
    env = {k: v for k, v in os.environ.items() if k != "LOGURU_AUTOINIT"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    before, sep, after = result.stderr.partition(f"{marker}\n")
    assert sep, f"Expected marker in stderr, got: {result.stderr!r}"
    assert before == ""
    assert "/login" in after
