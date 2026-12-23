"""The Consortium servers a harness run knows, and its connections to them."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping
from urllib.parse import urlsplit

from consortium.api.exceptions import ConsortiumAPIError
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerNotConnectedError, ServerRequestError
from consortium.harness.session import ServerSession

# Bounded so that a server that does not answer cannot stall a command, a tool call or
# the harness's exit.
_LOGIN_TIMEOUT_SECONDS = 10
_LOGOUT_TIMEOUT_SECONDS = 5

_DEFAULT_PORT = 9999


class Servers:
    """Connects to servers by name, any number of them at once.

    Nothing here picks a server for the caller: every request names its own, so it
    cannot reach another one because the connections changed in the meantime.
    """

    def __init__(self, configs: Mapping[str, ServerConfig]) -> None:
        self._configs = dict(configs)
        self._sessions: dict[str, ServerSession] = {}
        # One connection or disconnection at a time for each server.
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @property
    def configs(self) -> dict[str, ServerConfig]:
        """The servers that can be connected to, by name."""
        return dict(self._configs)

    @property
    def connected(self) -> list[str]:
        """The servers that are logged in to, by name."""
        return [name for name, session in self._sessions.items() if session.logged_in]

    @property
    def open_names(self) -> list[str]:
        """The servers that take requests: those logged in to, and any that logs in
        with its next request, as the one opened at startup does."""
        return list(self._sessions)

    def session(self, name: str) -> ServerSession:
        """The connection to a server.

        Raises:
            ServerNotConnectedError: There is none.
        """
        session = self._sessions.get(name)
        if session is None:
            raise ServerNotConnectedError(
                f"Not connected to a server named {name!r}. "
                f"Connected: {', '.join(self.connected) or 'none'}."
            )
        return session

    def open(self, name: str) -> ServerSession:
        """Connect without waiting: the first request logs in.

        For the server connected at startup, which may be slow or not running yet.
        """
        session = ServerSession(server=self._configs[name])
        self._sessions[name] = session
        return session

    async def connect(self, name: str) -> None:
        """Log in to a known server. Does nothing if it is logged in already.

        Raises:
            ServerRequestError: There is no such server, or logging in failed.
        """
        async with self._locks[name]:
            config = self._configs.get(name)
            if config is None:
                raise ServerRequestError(
                    f"No server is named {name!r}. "
                    f"Known servers: {', '.join(self._configs) or 'none'}."
                )
            session = self._sessions.get(name)
            if session is None:
                self._sessions[name] = await _logged_in(name=name, config=config)
            else:
                await _log_in(name=name, session=session)

    async def add(self, config: ServerConfig) -> str:
        """Log in to a server that is not in the configuration, remember it for the rest
        of the run, and return its name.

        Raises:
            ServerRequestError: It is connected already, or logging in failed, in which
                case it is not remembered.
        """
        # The account is in the name because approvals and permission rules go by name,
        # and one for a server must not carry over to another account on it, nor from
        # an encrypted connection to an unencrypted one.
        scheme = "https://" if config.use_tls else ""
        name = f"{scheme}{config.username}@{config.remote_host}:{config.remote_port}"
        async with self._locks[name]:
            if name in self._sessions:
                raise ServerRequestError(
                    f"Already connected to {name!r}. Disconnect from it first."
                )
            self._sessions[name] = await _logged_in(name=name, config=config)
            self._configs[name] = config
        return name

    async def disconnect(self, name: str) -> None:
        """Log out of a server, once the request it is answering is done.

        Raises:
            ServerNotConnectedError: It is not connected.
            ServerRequestError: It is busy, and still connected, or it is disconnected
                but logging out failed.
        """
        async with self._locks[name]:
            session = self.session(name)
            try:
                async with asyncio.timeout(_LOGOUT_TIMEOUT_SECONDS):
                    await session.close()
            except TimeoutError:
                if not session.closed:
                    raise ServerRequestError(
                        f"Still connected to {name!r}: it is busy with a request."
                    ) from None
                raise ServerRequestError(
                    f"Disconnected from {name!r}, but it did not answer the logout."
                ) from None
            except ConsortiumAPIError as exc:
                raise ServerRequestError(
                    f"Disconnected from {name!r}, but could not log out cleanly: {exc}"
                ) from exc
            finally:
                if session.closed:
                    del self._sessions[name]

    async def close(self) -> list[str]:
        """Disconnect from every server, and return what went wrong, if anything."""
        results = await asyncio.gather(
            *(self.disconnect(name) for name in self._sessions), return_exceptions=True
        )
        problems = []
        for result in results:
            if isinstance(result, ServerRequestError):
                problems.append(str(result))
            elif isinstance(result, BaseException):
                raise result
        return problems


async def _logged_in(name: str, config: ServerConfig) -> ServerSession:
    session = ServerSession(server=config)
    try:
        await _log_in(name=name, session=session)
    except BaseException:
        await session.close()
        raise
    return session


async def _log_in(name: str, session: ServerSession) -> None:
    try:
        async with asyncio.timeout(_LOGIN_TIMEOUT_SECONDS):
            async with session.rest_api():
                pass
    except TimeoutError:
        raise ServerRequestError(
            f"Could not connect to {name!r}: it did not answer in time."
        ) from None
    except ConsortiumAPIError as exc:
        # The transport's messages name the host and username, never the password.
        raise ServerRequestError(f"Could not connect to {name!r}: {exc}") from exc


def parse_address(address: str) -> tuple[str, str, int, bool]:
    """The username, host, port and whether to use TLS of a `[https://]user@host[:port]`
    address.

    Raises:
        ServerRequestError: It is not one, or it has a password in it.
    """
    usage = "Give the server as user@host:port, or https://user@host:port for TLS."
    use_tls = address.startswith("https://")
    address = address.removeprefix("https://")
    try:
        parts = urlsplit(f"//{address}")
        username, host, port = parts.username, parts.hostname, parts.port
    except ValueError:
        raise ServerRequestError(usage) from None
    if parts.password is not None:
        raise ServerRequestError(
            f"{usage} Leave the password out: it is asked for, without showing it."
        )
    if not username or not host or port == 0 or parts.netloc != address:
        raise ServerRequestError(usage)
    # An IPv6 address needs its brackets back to go in a URL.
    host = f"[{host}]" if ":" in host else host
    return username, host, _DEFAULT_PORT if port is None else port, use_tls
