import uuid
from datetime import datetime

from consortium.client.client_rest_api import RestAPI
from consortium.client.client_websockets_events_api import (
    WebsocketsEventsAPI,
)
from consortium.client.exceptions.client_session_exceptions import (
    ClientSessionAlreadyConnectedError,
    ClientSessionNotConnectedError,
)
from consortium.client.exceptions.rest_api_exceptions import RestAPINotLoggedInError
from consortium.client.repl_interface.completion_store import CompletionStore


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
        except BaseException as exc:
            try:
                await self.close()
            except Exception as cleanup_error:
                exc.add_note(f"Local session cleanup also failed: {cleanup_error}")
            raise

        self.datetime_connected = datetime.now()
        self.connected = True

    async def close(self) -> None:
        try:
            await self.websockets_api.close()
        finally:
            try:
                await self.rest_api.close()
            finally:
                self.connected = False

    async def disconnect(self) -> None:
        if not self.connected:
            raise ClientSessionNotConnectedError

        try:
            await self.websockets_api.close()
        finally:
            try:
                await self.rest_api.disconnect()
            finally:
                self.connected = False
