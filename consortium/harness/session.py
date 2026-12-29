"""Managed session with one Consortium server, shared across a harness run."""

import asyncio
import contextlib
import itertools
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self

from consortium.api.events import EventHandler, WebsocketsEventsAPI
from consortium.api.exceptions import (
    RestAPIOperationError,
    WebsocketsAPIError,
    WebsocketsAPIFailedToConnectError,
    WebsocketsAPIFailedToObtainTicketError,
)
from consortium.api.models.enums import EventType, State
from consortium.api.models.event_models import EventMessageModel
from consortium.api.models.server_models import ReleaseModel
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel
from consortium.api.rest import RestAPI
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerNotConnectedError, ServerRequestError

_TASK_WAIT_EVENTS: tuple[EventType, ...] = (
    EventType.TASK_COMPLETED,
    EventType.TASK_DELETED,
    EventType.AGENT_DELETED,
    EventType.AGENT_DEREGISTERED,
)
_EVENTS_CONNECT_TIMEOUT_SECONDS = 3.0
_EVENTS_FAILURE_COOLDOWN_SECONDS = 30.0
_EVENTS_DISCONNECT_TIMEOUT_SECONDS = 1.5
_CLOSE_TOTAL_TIMEOUT_SECONDS = 4.5

# Hold strong references to detached cleanup tasks until they complete so asyncio
# cannot garbage-collect them mid-flight or log unretrieved exceptions.
_BACKGROUND_CLEANUP_TASKS: set[asyncio.Task[Any]] = set()
_SESSION_IDS = itertools.count(1)


type TaskEventListener = Callable[[EventMessageModel], None]


@dataclass(frozen=True)
class ServerDetails:
    """Snapshot of a connected Consortium server's status and release info."""

    release: ReleaseModel
    username: str
    role: str
    running_listeners: int
    agents: int


class TaskEventsStream:
    """One live events WebSocket connection with local in-memory fan-out to waiters.

    Each connection gets its own `TaskEventsStream` and its own `WebsocketsEventsAPI`,
    subscribed once to task/agent lifecycle events for the life of the socket. Waiters
    attach and detach synchronous callbacks locally without server round-trips, so
    cancelling one waiter never interrupts another, and a reconnect replaces the stream
    rather than mutating an old one out from under existing waiters.
    """

    def __init__(self, events_api: WebsocketsEventsAPI) -> None:
        self.events_api = events_api
        self._listeners: set[TaskEventListener] = set()

    @property
    def active(self) -> bool:
        return self.events_api.connected and self.events_api.running

    def add_listener(self, listener: TaskEventListener) -> None:
        self._listeners.add(listener)

    def remove_listener(self, listener: TaskEventListener) -> None:
        self._listeners.discard(listener)

    async def dispatch(self, message: EventMessageModel) -> None:
        for listener in tuple(self._listeners):
            listener(message)

    async def wait_until_disconnected(self) -> None:
        await self.events_api.wait_until_disconnected()


class _SessionTicketSource:
    """Mints single-use WebSocket tickets through `ServerSession.rest_api()`.

    Keeps `ServerSession._lock` held only for the ticket HTTP POST, not across the
    subsequent WebSocket handshake or subscription exchange. Records `acquired_lock`
    once the REST lock is entered so a timeout spent waiting behind an unrelated busy
    REST call (such as an upload) does not trigger a false WebSocket cooldown.
    """

    def __init__(self, session: ServerSession) -> None:
        self._session = session
        self.acquired_lock = False

    async def issue_websocket_ticket(self) -> WebsocketTicketModel:
        async with self._session.rest_api() as rest_api:
            self.acquired_lock = True
            return await rest_api.issue_websocket_ticket()


def _schedule_events_disconnect(
    events: WebsocketsEventsAPI, *, abort_transport: bool = False
) -> asyncio.Task[Any]:
    """Start `events.disconnect()` in a tracked background task.

    When `abort_transport` is True, aborts the underlying socket immediately so a
    hung handshake or unresponsive server does not linger until the 10s close timeout.
    """
    websocket = getattr(events, "_websocket", None)
    if abort_transport:
        _abort_websocket_transport(websocket)
    task = asyncio.create_task(events.disconnect())

    def _finish(done_task: asyncio.Task[Any]) -> None:
        _BACKGROUND_CLEANUP_TASKS.discard(done_task)
        if not done_task.cancelled():
            with contextlib.suppress(BaseException):
                done_task.exception()

    _BACKGROUND_CLEANUP_TASKS.add(task)
    task.add_done_callback(_finish)
    return task


async def _disconnect_events_bounded(
    events: WebsocketsEventsAPI, *, timeout: float
) -> None:
    """Disconnect a `WebsocketsEventsAPI` without letting a stuck close stall callers.

    `WebsocketsEventsAPI.disconnect()` shields the websocket close handshake from
    cancellation (up to 10s), so awaiting it directly under `asyncio.timeout` still
    blocks. Running it in a task bounded by `asyncio.wait` lets callers move on after
    `timeout` and aborts the underlying transport if it is still open.
    """
    websocket = getattr(events, "_websocket", None)
    task = _schedule_events_disconnect(events)
    try:
        _, pending = await asyncio.wait((task,), timeout=timeout)
    except asyncio.CancelledError:
        _abort_websocket_transport(websocket)
        task.cancel()
        raise
    if pending:
        _abort_websocket_transport(websocket)
        task.cancel()


def _abort_websocket_transport(websocket: Any) -> None:
    transport = getattr(websocket, "transport", None)
    if transport is not None and hasattr(transport, "abort"):
        with contextlib.suppress(Exception):
            transport.abort()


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
            password=server.password.get_secret_value(),
            remote_host=server.remote_host,
            remote_port=server.remote_port,
            use_tls=server.use_tls,
            tls_ca_file=server.tls_ca_file,
        )
        self._events_stream: TaskEventsStream | None = None
        self._events_retry_after: float = 0.0
        self._session_id = next(_SESSION_IDS)
        self._login_generation = 0
        self._lock = asyncio.Lock()
        self._events_lock = asyncio.Lock()
        self._entered = False
        self._closed = False

    @property
    def session_id(self) -> int:
        """Process-unique monotonic identifier for this `ServerSession` instance."""
        return self._session_id

    @property
    def logged_in(self) -> bool:
        return self._rest_api.logged_in

    @property
    def login_generation(self) -> int:
        """Monotonic counter incremented on each login and 401 session discard."""
        return self._login_generation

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
                self._login_generation += 1
            try:
                yield self._rest_api
            except RestAPIOperationError as exc:
                if exc.status_code == 401 and exc.code == "UNAUTHORIZED_ERROR":
                    self._login_generation += 1
                    stream, self._events_stream = self._events_stream, None
                    self._events_retry_after = 0.0
                    # Fire-and-forget WS cleanup synchronously so a slow/cancelled WS
                    # close can never skip discarding the stale REST login below.
                    if stream is not None:
                        _schedule_events_disconnect(
                            stream.events_api, abort_transport=True
                        )
                    try:
                        async with asyncio.timeout(_CLOSE_TOTAL_TIMEOUT_SECONDS):
                            await self._rest_api.disconnect()
                    except Exception as cleanup_error:
                        exc.add_note(
                            f"Stale server session cleanup also failed: {cleanup_error}"
                        )
                raise

    async def task_events_stream(
        self, *, timeout: float = _EVENTS_CONNECT_TIMEOUT_SECONDS
    ) -> TaskEventsStream:
        """Return a connected `TaskEventsStream` shared across this server session.

        Each connection creates a fresh `WebsocketsEventsAPI` subscribed once to
        task/agent lifecycle events, so reconnecting never mutates an older stream out
        from under existing waiters. `self._lock` is held only while minting the
        ticket, never across the WebSocket handshake or subscribe exchange. After a
        WebSocket failure or setup timeout, subsequent calls fail fast during the
        cooldown window so callers fall back to REST polling immediately.

        Raises:
            ServerNotConnectedError: The session is closed.
            ServerRequestError: Logging in to mint a ticket failed.
            RestAPIOperationError: The session returned 401 Unauthorized when minting
                the ticket (after discarding stale local session state).
            WebsocketsAPIError: The events websocket could not be connected or
                subscribed within `timeout`, or is currently in failure cooldown.
        """
        loop = asyncio.get_running_loop()
        effective_timeout = min(timeout, _EVENTS_CONNECT_TIMEOUT_SECONDS)
        if effective_timeout <= 0:
            raise WebsocketsAPIFailedToConnectError
        deadline = loop.time() + effective_timeout

        try:
            async with asyncio.timeout(effective_timeout):
                await self._events_lock.acquire()
        except TimeoutError as exc:
            raise WebsocketsAPIFailedToConnectError from exc

        try:
            if self._closed:
                raise ServerNotConnectedError(
                    f"Disconnected from {self.server.remote_host}:"
                    f"{self.server.remote_port}."
                )
            existing = self._events_stream
            if existing is not None and existing.active:
                return existing

            now = loop.time()
            if now < self._events_retry_after:
                raise WebsocketsAPIFailedToConnectError

            # Detach any dead stream (never reconnect it in place so existing
            # waiters on the old instance continue seeing it as disconnected).
            stale = self._events_stream
            self._events_stream = None
            if stale is not None:
                _schedule_events_disconnect(stale.events_api, abort_transport=True)

            remaining_setup = deadline - loop.time()
            if remaining_setup <= 0:
                raise WebsocketsAPIFailedToConnectError

            events = WebsocketsEventsAPI(
                remote_host=self.server.remote_host,
                remote_port=self.server.remote_port,
                use_tls=self.server.use_tls,
                tls_ca_file=self.server.tls_ca_file,
            )
            stream = TaskEventsStream(events)
            ticket_source = _SessionTicketSource(self)
            ticket_source_arg: Any = ticket_source
            handlers: dict[str, EventHandler] = dict.fromkeys(
                _TASK_WAIT_EVENTS, stream.dispatch
            )

            async def _setup() -> None:
                await events.connect(rest_api=ticket_source_arg)
                # The safety poll covers the events that the role cannot read.
                await events.subscribe_to_permitted_events(handlers)

            # Run setup in a tracked task bounded by `asyncio.wait` instead of direct
            # `asyncio.timeout`: if a silent server ignores close frames, cancelling
            # `subscribe_to_events` triggers `events.disconnect()` which shields its
            # 10s close handshake. Aborting the socket transport BEFORE cancelling the
            # setup task unblocks the close immediately and avoids a 10s overrun.
            setup_task = asyncio.create_task(_setup())

            def _track_done(done_task: asyncio.Task[Any]) -> None:
                _BACKGROUND_CLEANUP_TASKS.discard(done_task)
                if not done_task.cancelled():
                    with contextlib.suppress(BaseException):
                        done_task.exception()

            _BACKGROUND_CLEANUP_TASKS.add(setup_task)
            setup_task.add_done_callback(_track_done)

            try:
                _, pending = await asyncio.wait((setup_task,), timeout=remaining_setup)
            except asyncio.CancelledError:
                _abort_websocket_transport(getattr(events, "_websocket", None))
                setup_task.cancel()
                _schedule_events_disconnect(events, abort_transport=True)
                raise

            if pending:
                _abort_websocket_transport(getattr(events, "_websocket", None))
                setup_task.cancel()
                _schedule_events_disconnect(events, abort_transport=True)
                # Only enter WS cooldown if we actually got past `self._lock`; timing
                # out while waiting behind an unrelated busy REST call is not a WS fault.
                if ticket_source.acquired_lock:
                    self._events_retry_after = (
                        loop.time() + _EVENTS_FAILURE_COOLDOWN_SECONDS
                    )
                raise WebsocketsAPIFailedToConnectError

            try:
                setup_task.result()
            except WebsocketsAPIFailedToObtainTicketError as exc:
                _schedule_events_disconnect(events, abort_transport=True)
                if (
                    isinstance(exc.__cause__, RestAPIOperationError)
                    and exc.__cause__.status_code == 401
                    and exc.__cause__.code == "UNAUTHORIZED_ERROR"
                ):
                    raise exc.__cause__ from None
                self._events_retry_after = (
                    loop.time() + _EVENTS_FAILURE_COOLDOWN_SECONDS
                )
                raise
            except WebsocketsAPIError:
                _schedule_events_disconnect(events, abort_transport=True)
                self._events_retry_after = (
                    loop.time() + _EVENTS_FAILURE_COOLDOWN_SECONDS
                )
                raise
            except BaseException:
                _schedule_events_disconnect(events, abort_transport=True)
                raise

            # No `await` between checking `_closed` and storing `_events_stream`, so
            # this publish step is atomic in asyncio without waiting on `self._lock`.
            if self._closed:
                _schedule_events_disconnect(events, abort_transport=True)
                raise ServerNotConnectedError(
                    f"Disconnected from {self.server.remote_host}:"
                    f"{self.server.remote_port}."
                )
            self._events_stream = stream
            return stream
        finally:
            self._events_lock.release()

    async def close(self) -> None:
        """Attempt to log out and close the underlying `RestAPI` and events sessions."""
        # Share one deadline across lock acquisition, closing the events WebSocket,
        # and logging out of REST so once `self._lock` is acquired, cleanup stays
        # within the remaining budget (`Servers.disconnect` caps the lock wait itself).
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _CLOSE_TOTAL_TIMEOUT_SECONDS
        async with self._lock:
            self._closed = True
            stream, self._events_stream = self._events_stream, None
            try:
                if stream is not None:
                    ws_budget = min(
                        _EVENTS_DISCONNECT_TIMEOUT_SECONDS,
                        max(0.0, deadline - loop.time()),
                    )
                    if ws_budget > 0:
                        await _disconnect_events_bounded(
                            stream.events_api, timeout=ws_budget
                        )
                    else:
                        _schedule_events_disconnect(
                            stream.events_api, abort_transport=True
                        )
            finally:
                rest_budget = max(0.0, deadline - loop.time())
                async with asyncio.timeout(rest_budget):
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
                user = await rest_api.get_own_user()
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
