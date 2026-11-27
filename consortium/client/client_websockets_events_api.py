import asyncio
import json
import urllib.parse
from collections.abc import Awaitable, Callable
from typing import Any

import websockets
from aiohttp import ClientError
from loguru import logger
from websockets import ConnectionClosed, InvalidHandshake, InvalidStatus

from consortium.client.client_rest_api import RestAPI
from consortium.client.exceptions.rest_api_exceptions import RestAPIError
from consortium.client.exceptions.websockets_api_exceptions import (
    EventHandlerNotSubscribedError,
    EventTypeNotSubscribedError,
    InvalidEventTypeError,
    InvalidServerWebsocketAPIResponseError,
    SeverWebsocketsAPIErrorResponseError,
    WebsocketsAPIAlreadyConnectedError,
    WebsocketsAPIFailedToConnectError,
    WebsocketsAPIFailedToObtainTicketError,
    WebsocketsAPIHandlerAlreadyRunningError,
    WebsocketsAPINotConnectedError,
    WebsocketsAPIReceiverError,
    WebsocketsAPITicketRejectedError,
)
from consortium.client.models.logging_models import LoggerType
from consortium.client.utils.lifecycle_utils import complete_cleanup

# An event handler is any coroutine function taking the raw event message dictionary as
# its only argument.
EventHandler = Callable[[dict[str, Any]], Awaitable[None]]

# The query parameter the server reads a handshake's ticket from.
_TICKET_QUERY_PARAMETER = "ticket"
# A handshake the server refuses to authenticate is rejected before it is accepted, which
# the server's ASGI stack reports as an HTTP error status on the handshake response rather
# than as a websocket close frame. 403 is what a rejected handshake actually arrives as,
# 401 is included because it is the other status an authentication failure can be reported
# with by an intermediary.
_HANDSHAKE_REJECTION_STATUS_CODES = (401, 403)
# The close code the server closes with when it refuses a handshake it has already
# accepted, which is the shape a rejection takes if anything in front of the server accepts
# the connection before the server gets to authenticate it.
_POLICY_VIOLATION_CLOSE_CODE = 1008


def _handshake_was_rejected(exception: InvalidHandshake | ConnectionClosed) -> bool:
    # Distinguishes "the server refused to authenticate this handshake" from "the server
    # could not be reached or is not a Consortium server at all". The server deliberately
    # gives no reason for a refusal, so nothing finer than that can be told apart here.
    if isinstance(exception, InvalidStatus):
        return exception.response.status_code in _HANDSHAKE_REJECTION_STATUS_CODES
    if isinstance(exception, ConnectionClosed):
        return (
            exception.rcvd is not None
            and exception.rcvd.code == _POLICY_VIOLATION_CLOSE_CODE
        )
    return False


class WebsocketsEventsAPI:
    def __init__(self, remote_host: str, remote_port: int):
        self.remote_host = remote_host
        self.remote_port = remote_port

        self.connected = False
        self.running = False

        self._websocket = None
        self._websocket_message_handler_task = None
        self._logger = logger.bind(
            logger_name=str(self),
            logger_type=LoggerType.CLIENT_WEBSOCKETS_EVENTS_API_LOGGER,
        )
        self._event_handlers = {}
        self._request_lock = asyncio.Lock()
        self._subscription_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._pending_response = None
        self._event_messages = asyncio.Queue()
        self._dispatcher_task = None
        self._failure = asyncio.Event()
        self._terminal_error = None
        self.callback_error = None

    def __str__(self):
        return f"Client Websockets Events API ({self.remote_host}:{self.remote_port})"

    # The REST API object is taken rather than a credential because the handshake's
    # credential is a ticket, and a ticket is single use: it authenticates exactly one
    # handshake and is spent the moment the server redeems it. Minting it here, from the
    # REST API, is what makes that safe by construction. Were the ticket passed in, the
    # caller would hold a value that is only good for one connection, and any second
    # `connect` call (a reconnect after a dropped connection, a session reconnecting after
    # the server restarts) that reused it would be refused by the server, which presents as
    # an intermittent server side fault rather than as the client error it is. The ticket
    # below is therefore a local and never an attribute: there is nothing to reuse.
    async def connect(self, rest_api: RestAPI) -> None:
        if self.connected:
            raise WebsocketsAPIAlreadyConnectedError

        ticket = await self._issue_ticket(rest_api=rest_api)
        query_string = urllib.parse.urlencode({_TICKET_QUERY_PARAMETER: ticket})

        try:
            self._websocket = await websockets.connect(
                f"ws://{self.remote_host}:{self.remote_port}/api/ws/events?{query_string}",
                open_timeout=10,
            )
        except (InvalidHandshake, ConnectionClosed) as exc:
            # A rejected handshake is called out separately from a connection that could
            # not be made at all: the ticket was fine when it was issued a moment ago, so a
            # rejection tells the operator something specific (it expired or was already
            # spent) and is worth saying rather than reporting as a generic failure.
            if _handshake_was_rejected(exc):
                raise WebsocketsAPITicketRejectedError from exc
            raise WebsocketsAPIFailedToConnectError from exc
        except (OSError, TimeoutError) as exc:
            raise WebsocketsAPIFailedToConnectError from exc

        self.connected = True
        self._failure.clear()
        self._terminal_error = None
        await self.start()

    async def disconnect(self) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._close_lock:
            self._terminate(
                WebsocketsAPIReceiverError("The connection was closed."), failed=False
            )
            websocket, self._websocket = self._websocket, None
            tasks = [
                task
                for task in (
                    self._websocket_message_handler_task,
                    self._dispatcher_task,
                )
                if task is not None and task is not asyncio.current_task()
            ]
            for task in tasks:
                task.cancel()
            try:
                if websocket is not None:
                    await complete_cleanup(websocket.close())
            except ConnectionClosed:
                pass
            finally:
                await asyncio.gather(*tasks, return_exceptions=True)
                self._websocket_message_handler_task = None
                self._dispatcher_task = None
                self._event_handlers.clear()
                self._event_messages = asyncio.Queue()

    async def start(self) -> None:
        if self.running:
            raise WebsocketsAPIHandlerAlreadyRunningError
        if not self.connected or self._websocket is None:
            raise WebsocketsAPINotConnectedError
        self.running = True
        self._websocket_message_handler_task = asyncio.create_task(
            self._websocket_message_handler_loop()
        )
        self._dispatcher_task = asyncio.create_task(self._dispatch_events())

    async def stop(self) -> None:
        await self.close()

    async def wait_for_failure(self) -> None:
        await self._failure.wait()
        raise self._terminal_error

    def _terminate(self, error: Exception, *, failed: bool = True) -> None:
        self.connected = False
        self.running = False
        if self._terminal_error is None:
            self._terminal_error = error
        if failed:
            self._failure.set()
        if self._pending_response is not None and not self._pending_response.done():
            self._pending_response.set_exception(self._terminal_error)

    async def subscribe_to_event(
        self,
        event_type: str,
        event_handler: EventHandler,
    ):
        async with self._subscription_lock:
            handlers = self._event_handlers.get(event_type)
            if handlers is not None:
                handlers.append(event_handler)
                return
            self._event_handlers[event_type] = [event_handler]
            try:
                await self._send_and_recv_message(
                    action="subscribe", events=[event_type]
                )
            except BaseException:
                self._event_handlers.pop(event_type, None)
                raise

    async def unsubscribe_from_event(
        self,
        event_type: str,
        event_handler: EventHandler | None,
    ) -> None:
        async with self._subscription_lock:
            handlers = self._event_handlers.get(event_type)
            if handlers is None:
                raise EventTypeNotSubscribedError(event_type=event_type)
            if event_handler is not None and event_handler not in handlers:
                raise EventHandlerNotSubscribedError(event_type=event_type)
            if event_handler is not None and len(handlers) > 1:
                handlers.remove(event_handler)
                return
            try:
                if self.connected:
                    await self._send_and_recv_message(
                        action="unsubscribe", events=[event_type]
                    )
            finally:
                self._event_handlers.pop(event_type, None)

    async def subscribe_to_events(
        self,
        event_handlers: dict[str, EventHandler],
    ) -> None:
        if not event_handlers:
            return
        async with self._subscription_lock:
            new_events: list[str] = []
            appended_handlers: list[tuple[str, EventHandler]] = []
            for event_type, event_handler in event_handlers.items():
                handlers = self._event_handlers.get(event_type)
                if handlers is not None:
                    handlers.append(event_handler)
                    appended_handlers.append((event_type, event_handler))
                else:
                    # Register before sending so events arriving before ack are not dropped.
                    self._event_handlers[event_type] = [event_handler]
                    new_events.append(event_type)

            if not new_events:
                return

            try:
                await self._send_and_recv_message(action="subscribe", events=new_events)
            except BaseException:
                for event_type in new_events:
                    self._event_handlers.pop(event_type, None)
                for event_type, event_handler in reversed(appended_handlers):
                    handlers = self._event_handlers.get(event_type)
                    if handlers is not None and event_handler in handlers:
                        # Remove from the tail so a pre-existing identical handler stays.
                        del handlers[
                            len(handlers) - 1 - handlers[::-1].index(event_handler)
                        ]
                raise

    async def unsubscribe_from_events(
        self,
        event_handlers: dict[str, EventHandler | None],
    ) -> None:
        if not event_handlers:
            return
        async with self._subscription_lock:
            error: Exception | None = None
            events_to_unsubscribe: list[str] = []
            for event_type, event_handler in event_handlers.items():
                handlers = self._event_handlers.get(event_type)
                if handlers is None:
                    error = error or EventTypeNotSubscribedError(event_type=event_type)
                    continue
                if event_handler is not None and event_handler not in handlers:
                    error = error or EventHandlerNotSubscribedError(
                        event_type=event_type
                    )
                    continue
                if event_handler is not None and len(handlers) > 1:
                    handlers.remove(event_handler)
                    continue
                events_to_unsubscribe.append(event_type)

            if events_to_unsubscribe:
                try:
                    if self.connected:
                        await self._send_and_recv_message(
                            action="unsubscribe", events=events_to_unsubscribe
                        )
                except Exception as exc:
                    error = error or exc
                finally:
                    for event_type in events_to_unsubscribe:
                        self._event_handlers.pop(event_type, None)

            if error is not None:
                raise error

    async def get_all_events(self):
        return (await self._send_and_recv_message(action="get_all_events"))["data"]

    async def get_subscribed_events(self):
        return (await self._send_and_recv_message(action="get_subscribed_events"))[
            "data"
        ]

    async def get_unsubscribed_events(self):
        return (await self._send_and_recv_message(action="get_unsubscribed_events"))[
            "data"
        ]

    async def get_all_event_handlers(
        self,
    ) -> dict[str, list[Callable[[dict[str, Any]], None]]]:
        return self._event_handlers

    async def get_event_handlers_by_event_type(
        self,
        event_type: str,
    ) -> list[Callable[[dict[str, Any]], None]]:
        if event_type not in self._event_handlers:
            raise InvalidEventTypeError(event_type=event_type)
        return self._event_handlers.get(event_type, [])

    # Obtains one freshly issued ticket for one handshake. Private and called only from
    # `connect` so that no caller can mint a ticket ahead of time and hold onto it.
    # `ClientError` is caught alongside the client's own REST API errors because a REST
    # call that fails at the transport level (the server having gone away, which is exactly
    # the case a reconnect is trying to recover from) raises out of aiohttp rather than
    # being wrapped by the REST API. Either way the caller sees a websockets API error, so
    # a failed connection attempt is cleaned up as one.
    @staticmethod
    async def _issue_ticket(rest_api: RestAPI) -> str:
        try:
            ticket_response = await rest_api.issue_websocket_ticket()
        except (RestAPIError, ClientError) as exc:
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=str(exc),
            ) from exc

        try:
            return ticket_response["ticket"]
        except KeyError, TypeError:
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=(
                    "The server did not return a ticket. The server is likely not a "
                    "valid Consortium server instance."
                ),
            ) from None

    async def _send_message(
        self,
        action: str,
        events: list[str] | None = None,
    ) -> None:
        if not self.connected or self._websocket is None:
            raise WebsocketsAPINotConnectedError

        if events is None:
            message = {"action": action}
        else:
            message = {"action": action, "events": events}

        await self._websocket.send(json.dumps(message))

        self._logger.debug("Sent message: {}", message)

    async def _send_and_recv_message(
        self,
        action: str,
        events: list[str] | None = None,
    ) -> dict[str, Any]:
        async with self._request_lock:
            if not self.connected or not self.running:
                raise self._terminal_error or WebsocketsAPINotConnectedError()
            pending = asyncio.get_running_loop().create_future()
            self._pending_response = pending
            try:
                await self._send_message(action=action, events=events)
                response = await pending
            except asyncio.CancelledError as exc:
                # Without correlation IDs a cancelled exchange makes later replies ambiguous.
                if self.connected:
                    self._terminate(
                        WebsocketsAPIReceiverError("A control exchange was cancelled.")
                    )
                    try:
                        await self.close()
                    except Exception as cleanup_error:
                        exc.add_note(f"Websocket cleanup also failed: {cleanup_error}")
                raise
            except (ConnectionClosed, OSError) as exc:
                error = WebsocketsAPIReceiverError(str(exc))
                self._terminate(error)
                try:
                    await self.close()
                except Exception as cleanup_error:
                    error.add_note(f"Websocket cleanup also failed: {cleanup_error}")
                raise error from exc
            finally:
                if not pending.done():
                    pending.cancel()
                elif not pending.cancelled():
                    pending.exception()
                self._pending_response = None
            if not response["success"]:
                raise SeverWebsocketsAPIErrorResponseError(
                    error_message="\n".join(
                        f"{error['code']}: {error['message']}"
                        for error in response["errors"]
                    )
                )
            return response

    @staticmethod
    def _decode_message(raw_message: str | bytes) -> dict[str, Any]:
        try:
            message = json.loads(raw_message)
            if not isinstance(message, dict):
                raise ValueError("Expected a message object.")
            if message.get("type") == "event":
                if not (
                    isinstance(message.get("event_type"), str)
                    and isinstance(message.get("message"), str)
                    and isinstance(message.get("data"), dict)
                ):
                    raise ValueError("Invalid event message.")
            elif message.get("type") == "response":
                if type(message.get("success")) is not bool:
                    raise ValueError("Missing response status.")
                if message["success"]:
                    if (
                        not isinstance(message.get("message"), str)
                        or "data" not in message
                    ):
                        raise ValueError("Invalid successful response.")
                elif not (
                    isinstance(message.get("errors"), list)
                    and message["errors"]
                    and all(
                        isinstance(error, dict)
                        and isinstance(error.get("code"), str)
                        and isinstance(error.get("message"), str)
                        for error in message["errors"]
                    )
                ):
                    raise ValueError("Invalid error response.")
            else:
                raise ValueError("Unknown message type.")
        except (ValueError, TypeError) as exc:
            raise InvalidServerWebsocketAPIResponseError from exc
        return message

    async def _websocket_message_handler_loop(self) -> None:
        try:
            while True:
                message = self._decode_message(await self._websocket.recv())
                self._logger.debug("Received message: {}", message)
                if message["type"] == "response":
                    pending = self._pending_response
                    if pending is None or pending.done():
                        raise InvalidServerWebsocketAPIResponseError
                    pending.set_result(message)
                else:
                    handlers = tuple(
                        self._event_handlers.get(message["event_type"], ())
                    )
                    self._event_messages.put_nowait((message, handlers))
        except asyncio.CancelledError:
            if self._terminal_error is None:
                self._terminate(
                    WebsocketsAPIReceiverError("The receiver was cancelled.")
                )
            raise
        except Exception as exc:
            error = WebsocketsAPIReceiverError(str(exc))
            error.__cause__ = exc
            self._terminate(error)
        finally:
            self.running = False

    async def _dispatch_events(self) -> None:
        try:
            while self.connected:
                message, handlers = await self._event_messages.get()
                for handler in handlers:
                    if handler not in self._event_handlers.get(
                        message["event_type"], ()
                    ):
                        continue
                    try:
                        await handler(message)
                    except asyncio.CancelledError as exc:
                        if asyncio.current_task().cancelling():
                            raise
                        self._report_callback_error(message, exc)
                    except Exception as exc:
                        self._report_callback_error(message, exc)
        finally:
            if self.connected:
                self._terminate(
                    WebsocketsAPIReceiverError("The event dispatcher stopped.")
                )

    def _report_callback_error(
        self, message: dict[str, Any], error: BaseException
    ) -> None:
        self.callback_error = error
        self._logger.error(
            "Event callback failed for {}: {}", message["event_type"], error
        )
