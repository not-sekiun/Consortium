import asyncio
import socket

import pytest
from pydantic import SecretStr

from consortium.api.exceptions import RestAPIConnectionError, RestAPIOperationError
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerNotConnectedError
from consortium.harness.session import ServerSession
from consortium.harness.ui.banner import fetch_server_details
from tests.harness_tests.fakes import FakeConsortiumServer, running_server

pytestmark = pytest.mark.anyio


async def _fetch_version(session: ServerSession) -> str:
    async with session.rest_api() as rest_api:
        return (await rest_api.get_server_release()).version


async def test_reuses_one_session_across_requests_then_logs_out_once():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        async with ServerSession(server=server) as session:
            details = await fetch_server_details(session=session)
            first_version = await _fetch_version(session=session)
            second_version = await _fetch_version(session=session)

            assert fake.logins == [("admin", "hunter2")]
            assert fake.logouts == []

        assert details is not None
        assert details.username == "admin"
        assert details.role == "ADMIN"
        assert details.release.version == "0.1.0a1"
        assert first_version == "0.1.0a1"
        assert second_version == "0.1.0a1"
        assert fake.release_calls == 3
        assert fake.logins == [("admin", "hunter2")]
        assert fake.logouts == ["token-1"]


async def test_entering_without_making_requests_does_not_connect():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        async with ServerSession(server=server):
            pass

    assert fake.logins == []
    assert fake.logouts == []


async def test_concurrent_first_callers_share_one_login():
    fake = FakeConsortiumServer()
    fake.login_started = asyncio.Event()
    fake.login_gate = asyncio.Event()
    async with running_server(fake=fake) as server:
        async with ServerSession(server=server) as session:
            first_task = asyncio.create_task(_fetch_version(session=session))
            await fake.login_started.wait()
            second_task = asyncio.create_task(_fetch_version(session=session))
            third_task = asyncio.create_task(fetch_server_details(session=session))
            # Let the waiting callers queue on the session lock before login completes.
            await asyncio.sleep(0)
            fake.login_gate.set()
            first, second, details = await asyncio.gather(
                first_task, second_task, third_task
            )

        assert first == "0.1.0a1"
        assert second == "0.1.0a1"
        assert details is not None
        assert fake.logins == [("admin", "hunter2")]
        assert fake.logouts == ["token-1"]


async def test_connects_later_after_an_unreachable_first_attempt():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = ServerConfig(
        remote_host="127.0.0.1",
        remote_port=port,
        username="admin",
        password=SecretStr("hunter2"),
    )
    fake = FakeConsortiumServer()

    try:
        async with ServerSession(server=server) as session:
            # While the socket is bound but not listening, connections are refused
            # and no other process can claim the port.
            with pytest.raises(RestAPIConnectionError):
                async with session.rest_api() as rest_api:
                    await rest_api.get_server_release()

            async with running_server(fake=fake, sock=sock):
                assert await _fetch_version(session=session) == "0.1.0a1"
                assert fake.logins == [("admin", "hunter2")]
    finally:
        sock.close()


async def test_revoked_session_discards_stale_token_and_serializes_waiting_caller():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        async with ServerSession(server=server) as session:
            assert await _fetch_version(session=session) == "0.1.0a1"
            assert fake.logins == [("admin", "hunter2")]

            # Hold the next /release call in flight, revoke token-1 while it is
            # active, and queue a second caller behind it on the same session.
            fake.release_started = asyncio.Event()
            fake.release_gate = asyncio.Event()

            async def failing_call() -> None:
                async with session.rest_api() as rest_api:
                    await rest_api.get_server_release()

            first = asyncio.create_task(failing_call())
            await fake.release_started.wait()
            second = asyncio.create_task(_fetch_version(session=session))
            await asyncio.sleep(0)

            fake.active_tokens.clear()
            fake.release_gate.set()
            fake.release_gate = None

            with pytest.raises(RestAPIOperationError) as raised:
                await first
            assert raised.value.status_code == 401
            assert raised.value.code == "UNAUTHORIZED_ERROR"

            # The waiting caller runs after the stale session is discarded,
            # logs in fresh, and succeeds cleanly without racing disconnect().
            assert await second == "0.1.0a1"
            assert len(fake.logins) == 2

    assert fake.logouts == ["token-2"]


async def test_disconnect_failure_propagates_on_normal_exit():
    fake = FakeConsortiumServer()
    fake.logout_status = 500
    async with running_server(fake=fake) as server:
        with pytest.raises(RestAPIOperationError) as raised:
            async with ServerSession(server=server) as session:
                await _fetch_version(session=session)

        assert raised.value.status_code == 500
        assert fake.logouts == ["token-1"]


async def test_body_exception_is_preserved_even_if_disconnect_fails():
    fake = FakeConsortiumServer()
    fake.logout_status = 500
    async with running_server(fake=fake) as server:
        with pytest.raises(ValueError, match="boom") as raised:
            async with ServerSession(server=server) as session:
                await _fetch_version(session=session)
                raise ValueError("boom")

        assert any(
            "Server session disconnect also failed" in note
            for note in raised.value.__notes__
        )
        assert fake.logouts == ["token-1"]


async def test_single_use_session_rejects_closed_or_nested_use():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        session = ServerSession(server=server)
        async with session:
            with pytest.raises(RuntimeError, match="already entered"):
                async with session:
                    pass

        with pytest.raises(RuntimeError, match="closed"):
            async with session:
                pass

        with pytest.raises(ServerNotConnectedError, match="Disconnected"):
            async with session.rest_api():
                pass
