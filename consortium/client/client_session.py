import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime

from loguru import logger

from consortium.client.client_rest_api import RestAPI
from consortium.client.client_websockets_events_api import (
    WebsocketsEventsAPI,
)
from consortium.client.exceptions.client_session_exceptions import (
    ClientSessionAlreadyConnectedError,
    ClientSessionNotConnectedError,
)
from consortium.client.exceptions.rest_api_exceptions import RestAPINotLoggedInError
from consortium.client.models.logging_models import LoggerType
from consortium.client.repl_interface.completion_store import (
    CompletionCollection,
    CompletionStore,
)
from consortium.client.utils.printer_utils import print_error


class ClientSession:
    def __init__(
        self,
        username: str,
        password: str,
        remote_host: str,
        remote_port: int,
    ):
        self.client_session_id = uuid.uuid4()
        self.name = ""
        self.description = ""
        self.username = username
        self.password = password
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.connected = False
        self.datetime_connected = None

        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.CLIENT_SESSION_LOGGER
        )
        self.rest_api = RestAPI(
            username=self.username,
            password=self.password,
            remote_host=self.remote_host,
            remote_port=self.remote_port,
        )
        self.websockets_api = WebsocketsEventsAPI(
            remote_host=self.remote_host,
            remote_port=self.remote_port,
        )
        self.completion_store = CompletionStore(
            rest_api=self.rest_api,
            websockets_api=self.websockets_api,
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.client_session_id})"

    def _completion_data_error(
        self, collection: CompletionCollection, exc: Exception
    ) -> None:
        message = f"Failed to refresh {collection.replace('_', ' ')} completion data."
        if hasattr(self, "_logger"):
            self._logger.warning("{}: {}", message, exc)
        # Background sessions have no active interpreter listener, so avoid printing over another prompt.
        if getattr(self.completion_store, "_change_listeners", None):
            print_error(message, exc=exc)

    async def _teardown(self, rest_cleanup: Callable[[], Awaitable[None]]) -> None:
        errors: list[Exception] = []
        interrupt: BaseException | None = None
        steps = (
            # Skip websocket unsubscribes since the socket is closed immediately after.
            lambda: self.completion_store.stop(unsubscribe=False),
            self.websockets_api.close,
            rest_cleanup,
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
            await self.websockets_api.connect(rest_api=self.rest_api)
            await self.completion_store.start(on_error=self._completion_data_error)
        except BaseException as exc:
            try:
                await self.close()
            except Exception as cleanup_error:
                exc.add_note(f"Local session cleanup also failed: {cleanup_error}")
            raise

        self.datetime_connected = datetime.now()
        self.connected = True

    async def close(self) -> None:
        await self._teardown(self.rest_api.close)

    async def disconnect(self) -> None:
        if not self.connected:
            raise ClientSessionNotConnectedError

        await self._teardown(self.rest_api.disconnect)
