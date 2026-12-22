"""Managed session with one Consortium server, shared across a harness run."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.enums import State
from consortium.api.models.server_models import ReleaseModel
from consortium.api.rest import RestAPI
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerNotConnectedError, ServerRequestError


@dataclass(frozen=True)
class ServerDetails:
    """Snapshot of a connected Consortium server's status and release info."""

    release: ReleaseModel
    username: str
    role: str
    running_listeners: int
    agents: int


class ServerSession:
    """One `RestAPI` session reused by every server call in a harness run.

    Single-use lifecycle: entering does not block on the network so the harness
    can start even while the server is slow or unreachable. Calls to
    `rest_api()` serialize on the session lock, log in on first use, reuse the
    same logged-in client, and discard stale local state on `401
    UNAUTHORIZED_ERROR` so a later call can log in again. Closing (or exiting
    `async with`) attempts to log out and closes the underlying HTTP client.
    """

    def __init__(self, server: ServerConfig) -> None:
        self.server = server
        self._rest_api = RestAPI(
            username=server.username,
            password=server.password,
            remote_host=server.remote_host,
            remote_port=server.remote_port,
        )
        self._lock = asyncio.Lock()
        self._entered = False
        self._closed = False

    @property
    def logged_in(self) -> bool:
        return self._rest_api.logged_in

    @property
    def closed(self) -> bool:
        return self._closed

    async def __aenter__(self) -> Self:
        if self._closed:
            raise RuntimeError("ServerSession is closed.")
        if self._entered:
            raise RuntimeError("ServerSession is already entered.")
        self._entered = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            await self.close()
        except Exception as cleanup_error:
            if exc_val is not None:
                exc_val.add_note(
                    f"Server session disconnect also failed: {cleanup_error}"
                )
                return
            raise

    @asynccontextmanager
    async def rest_api(self) -> AsyncGenerator[RestAPI]:
        """Yield the logged-in `RestAPI`, logging in on first use.

        Holds the session lock for the duration of the block so concurrent
        callers cannot close or invalidate the shared client underneath an
        in-flight request. If a request fails with `401 UNAUTHORIZED_ERROR`,
        the stale local session is discarded so a later request can log in
        again.

        Raises:
            ServerNotConnectedError: The session is closed.
            ServerRequestError: The server answered the login with an error.
        """
        async with self._lock:
            if self._closed:
                raise ServerNotConnectedError(
                    f"Disconnected from {self.server.remote_host}:"
                    f"{self.server.remote_port}."
                )
            if not self._rest_api.logged_in:
                try:
                    await self._rest_api.connect()
                except RestAPIOperationError as exc:
                    # Without its message, which could repeat the password it was sent
                    # and would reach the model.
                    raise ServerRequestError(
                        f"The server at {self.server.remote_host}:"
                        f"{self.server.remote_port} answered the login with HTTP "
                        f"{exc.status_code}."
                    ) from None
            try:
                yield self._rest_api
            except RestAPIOperationError as exc:
                if exc.status_code == 401 and exc.code == "UNAUTHORIZED_ERROR":
                    try:
                        await self._rest_api.disconnect()
                    except Exception as cleanup_error:
                        exc.add_note(
                            f"Stale server session cleanup also failed: {cleanup_error}"
                        )
                raise

    async def close(self) -> None:
        """Attempt to log out and close the underlying `RestAPI` session."""
        async with self._lock:
            self._closed = True
            await self._rest_api.disconnect()


async def fetch_server_details(
    session: ServerSession, timeout: float = 10
) -> ServerDetails | None:
    """Read release, role, listener, and agent counts over the shared server session.

    Returns None when the server cannot be reached or rejects the request.
    """
    try:
        async with asyncio.timeout(timeout):
            async with session.rest_api() as rest_api:
                release = await rest_api.get_server_release()
                listeners = await rest_api.get_all_listeners()
                user = await rest_api.get_own_user_info()
                agents = await rest_api.get_all_agents()
    except Exception:  # noqa: BLE001 - callers only report whether it is connected
        return None
    return ServerDetails(
        release=release,
        username=session.server.username,
        role=user.role.name,
        running_listeners=sum(
            listener.status.state == State.RUNNING for listener in listeners
        ),
        agents=len(agents),
    )
