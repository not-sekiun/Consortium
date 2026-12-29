import asyncio
import uuid
from datetime import datetime

from loguru import logger
from pydantic import SecretStr

from consortium.api.events import WebsocketsEventsAPI
from consortium.api.exceptions import (
    RestAPIError,
    RestAPINotLoggedInError,
    RestAPIOperationError,
    WebsocketsAPIFailedToObtainTicketError,
    WebsocketsAPITicketRejectedError,
    WebsocketsEventsAccessRevokedError,
)
from consortium.api.rest import RestAPI
from consortium.client.exceptions.client_session_exceptions import (
    ClientSessionAlreadyConnectedError,
    ClientSessionNotConnectedError,
)
from consortium.client.models.logging_models import LoggerType
from consortium.client.repl_interface.completion_store import CompletionStore
from consortium.client.ui.messages import print_error, print_warning


class ClientSession:
    def __init__(
        self,
        username: str,
        password: SecretStr,
        remote_host: str,
        remote_port: int,
        use_tls: bool,
        tls_ca_file: str | None,
    ):
        self.client_session_id = uuid.uuid4()
        self.name = ""
        self.description = ""
        self.username = username
        self.password = password
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.use_tls = use_tls
        self.tls_ca_file = tls_ca_file
        self.connected = False
        self.datetime_connected = None
        self._live_updates_lost = False

        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.CLIENT_SESSION_LOGGER
        )
        self.rest_api = RestAPI(
            username=self.username,
            password=self.password.get_secret_value(),
            remote_host=self.remote_host,
            remote_port=self.remote_port,
            use_tls=self.use_tls,
            tls_ca_file=self.tls_ca_file,
        )
        self.websockets_api = WebsocketsEventsAPI(
            remote_host=self.remote_host,
            remote_port=self.remote_port,
            use_tls=self.use_tls,
            tls_ca_file=self.tls_ca_file,
        )
        self.completion_store = CompletionStore(
            rest_api=self.rest_api,
            websockets_api=self.websockets_api,
            on_error=self._completion_data_error,
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.client_session_id})"

    def __repr__(self) -> str:
        return (
            f"ClientSession("
            f"username={self.username!r}, "
            f"password={self.password!r}, "
            f"remote_host={self.remote_host!r}, "
            f"remote_port={self.remote_port!r}, "
            f"use_tls={self.use_tls!r}, "
            f"tls_ca_file={self.tls_ca_file!r}, "
            f"connected={self.connected!r}"
            f")"
        )

    def update_credentials(self, username: str, password: SecretStr) -> None:
        self.username = username
        self.password = password
        self.rest_api.username = username
        self.rest_api.password = password

    def _completion_data_error(self, label: str, exc: Exception) -> None:
        message = f"Failed to refresh {label} completion data."
        self._logger.warning("{}: {}", message, exc)
        # Completions open while typing, so what the user may not list only offers no
        # completions. Commands still report it.
        if isinstance(exc, RestAPIOperationError) and exc.status_code == 403:
            return
        print_error(message, exc=exc)

    async def _teardown(self) -> None:
        errors: list[Exception] = []
        interrupt: BaseException | None = None
        steps = (
            self.completion_store.stop,
            self.websockets_api.disconnect,
            self.rest_api.disconnect,
        )
        try:
            for step in steps:
                try:
                    await step()
                except Exception as exc:
                    errors.append(exc)
                except BaseException as exc:
                    if interrupt is not None:
                        exc.add_note(
                            f"Earlier session teardown step also failed: {interrupt}"
                        )
                    interrupt = exc
        finally:
            self.connected = False

        if interrupt is not None:
            for earlier_exc in errors:
                interrupt.add_note(
                    f"Earlier session teardown step also failed: {earlier_exc}"
                )
            raise interrupt
        if errors:
            latest_exc = errors[-1]
            for earlier_exc in errors[:-1]:
                if earlier_exc is not latest_exc:
                    latest_exc.add_note(
                        f"Earlier session teardown step also failed: {earlier_exc}"
                    )
            raise latest_exc

    async def connect(self):
        if self.connected:
            raise ClientSessionAlreadyConnectedError

        try:
            await self.rest_api.connect()
            if self.rest_api.json_web_token is None:
                raise RestAPINotLoggedInError(
                    remote_host=self.remote_host,
                    remote_port=self.remote_port,
                )
            await self._connect_websockets_api()
            await self.completion_store.start()
        except BaseException as exc:
            # A failure after login still logs the new server-side session out.
            try:
                await self._teardown()
            except Exception as cleanup_error:
                exc.add_note(f"Local session cleanup also failed: {cleanup_error}")
            raise

        self.datetime_connected = datetime.now()
        self.connected = True

    # A session works without the events websocket if the role may not use it.
    async def _connect_websockets_api(self) -> None:
        try:
            await self.websockets_api.connect(rest_api=self.rest_api)
        except WebsocketsAPIFailedToObtainTicketError as exc:
            cause = exc.__cause__
            if not isinstance(cause, RestAPIOperationError) or cause.status_code != 403:
                raise
        # The ticket is new, so the permission is what the handshake was refused for.
        except WebsocketsAPITicketRejectedError:
            pass
        else:
            self._live_updates_lost = False
            return
        self._live_updates_lost = True
        self._warn_live_updates_are_off()

    @staticmethod
    def _warn_live_updates_are_off() -> None:
        print_warning(
            "Live updates are off: the server refused the events connection, which "
            "requires the USE_EVENTS_WEBSOCKET permission. New agents, task results and "
            "finished listeners and agent generators will not be announced."
        )

    # Returns or raises like the events websocket's own method, except that a role that
    # only loses the permission for it goes on without it.
    async def wait_until_disconnected(self) -> None:
        if self._live_updates_lost:
            await asyncio.get_running_loop().create_future()
        try:
            await self.websockets_api.wait_until_disconnected()
        except WebsocketsEventsAccessRevokedError:
            if not await self._is_logged_in():
                raise
            await self.websockets_api.disconnect()
            self.completion_store.stop_watching()
            self._live_updates_lost = True
            self._warn_live_updates_are_off()

    async def _is_logged_in(self) -> bool:
        try:
            await self.rest_api.get_own_user()
        except RestAPIOperationError as exc:
            return exc.status_code != 401
        except RestAPIError:
            return False
        return True

    async def disconnect(self) -> None:
        if not self.connected:
            raise ClientSessionNotConnectedError

        await self._teardown()
