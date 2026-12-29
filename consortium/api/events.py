"""Typed client for the Consortium server's events websocket (`/api/ws/events`).

Handlers receive an `EventMessageModel` for each subscribed event. If an incoming
frame fails validation, the receiver stops and `wait_until_disconnected()` raises
`WebsocketsEventsReceiverError` with `InvalidServerWebsocketAPIResponseError` as its
cause.
"""

import asyncio
import json
import ssl
import urllib.parse
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Self, overload

import websockets
from aiohttp import ClientError
from loguru import logger
from pydantic import TypeAdapter, ValidationError
from websockets import ConnectionClosed, InvalidHandshake, InvalidStatus

from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    EventHandlerNotSubscribedError,
    EventTypeNotSubscribedError,
    InvalidEventTypeError,
    InvalidServerWebsocketAPIResponseError,
    RestAPIError,
    WebsocketsAPIAlreadyConnectedError,
    WebsocketsAPIFailedToConnectError,
    WebsocketsAPIFailedToObtainTicketError,
    WebsocketsAPINotConnectedError,
    WebsocketsAPITicketRejectedError,
    WebsocketsEventsAccessRevokedError,
    WebsocketsEventsConnectionLostError,
    WebsocketsEventsErrorResponseError,
    WebsocketsEventsReceiverError,
)
from consortium.api.models.enums import EventType
from consortium.api.models.event_models import (
    EventMessageModel,
    EventsWebsocketErrorCode,
    ServerMessageModel,
    SuccessResponseMessageModel,
)
from consortium.api.rest import RestAPI

# An event handler is any coroutine function taking the event message as its only
# argument.
EventHandler = Callable[[EventMessageModel], Awaitable[None]]

# The `logger_type` this transport's log records are bound with.
_LOGGER_TYPE = "CLIENT_WEBSOCKETS_EVENTS_API_LOGGER"

_server_message_adapter: TypeAdapter[ServerMessageModel] = TypeAdapter(
    ServerMessageModel
)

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


# The events that a rejected subscription may not have. Raises the error again if it was
# rejected for another reason.
def _forbidden_events(error: WebsocketsEventsErrorResponseError) -> set[str]:
    forbidden_events = {
        item.detail["event"]
        for item in error.errors
        if item.code is EventsWebsocketErrorCode.FORBIDDEN_EVENT_TYPE_ERROR
        and item.detail is not None
    }
    if not forbidden_events:
        raise error
    return forbidden_events


class WebsocketsEventsAPI:
    """Client for the server's events websocket.

    Pass a logged-in `RestAPI` to the constructor to use `async with`. The
    client connects on entry and disconnects on exit. Each connection uses
    a fresh ticket and requires the `USE_EVENTS_WEBSOCKET` permission.

    Alternatively, supply the host and port at construction and pass the
    `RestAPI` to `connect()`. Only a `RestAPI` passed to the constructor
    supplies defaults for the host, port and TLS settings.

    Events are delivered to subscribed handlers (`EventHandler`): coroutine
    functions that receive an `EventMessageModel`. Handlers run one at a time,
    in the order events arrived, so a slow handler delays every event behind
    it. An exception raised by a handler is stored in `callback_error` (and
    logged when `consortium.api` logging is enabled) and does not stop
    delivery.

    Cancelling a subscription change or event query while sending the request
    or waiting for its response closes the connection. After reconnecting,
    register handlers again.

    Args:
        remote_host: Host of the server. Defaults to `rest_api.remote_host`.
        remote_port: Port of the server. Defaults to `rest_api.remote_port`.
        rest_api: Source of connection tickets. May instead be passed to
            `connect()`.
        use_tls: Whether to connect over WSS. Defaults to `rest_api.use_tls`, or
            to False without a `rest_api`.
        tls_ca_file: Path to a PEM file of the certificates to trust in place of
            the system's. Defaults to `rest_api.tls_ca_file`. Only used with
            `use_tls`.

    Attributes:
        remote_host: Host of the server.
        remote_port: Port of the server.
        use_tls: Whether connections are made over WSS.
        tls_ca_file: Path to the certificates to trust, if not the system's.
        connected: Whether the websocket is currently connected.
        running: Whether the receiver is currently running.
        callback_error: The most recent exception raised by an event handler,
            or `None` if none has raised.

    Raises:
        TypeError: If neither (`remote_host`, `remote_port`) nor `rest_api`
            is provided.
    """

    @overload
    def __init__(
        self,
        remote_host: str,
        remote_port: int,
        rest_api: RestAPI | None = None,
        use_tls: bool | None = None,
        tls_ca_file: str | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        remote_host: str | None = None,
        remote_port: int | None = None,
        *,
        rest_api: RestAPI,
        use_tls: bool | None = None,
        tls_ca_file: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        remote_host: str | None = None,
        remote_port: int | None = None,
        rest_api: RestAPI | None = None,
        use_tls: bool | None = None,
        tls_ca_file: str | None = None,
    ) -> None:
        if rest_api is not None:
            if remote_host is None:
                remote_host = rest_api.remote_host
            if remote_port is None:
                remote_port = rest_api.remote_port
            if use_tls is None:
                use_tls = rest_api.use_tls
            if tls_ca_file is None:
                tls_ca_file = rest_api.tls_ca_file
        if remote_host is None or remote_port is None:
            raise TypeError(
                "WebsocketsEventsAPI requires either (remote_host, remote_port) "
                "or rest_api."
            )

        self.remote_host = remote_host
        self.remote_port = remote_port
        self.use_tls = bool(use_tls)
        self.tls_ca_file = tls_ca_file
        self._rest_api = rest_api

        self.connected = False
        self.running = False

        self._websocket = None
        self._websocket_message_handler_task = None
        self._logger = logger.bind(
            logger_name=str(self),
            logger_type=_LOGGER_TYPE,
        )
        self._event_handlers = {}
        self._request_lock = asyncio.Lock()
        self._subscription_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._pending_response = None
        self._event_messages = asyncio.Queue()
        self._dispatcher_task = None
        self._ended = asyncio.Event()
        self._failed = False
        self._terminal_error = None
        self.callback_error = None

    def __str__(self):
        return f"Client Websockets Events API ({self.remote_host}:{self.remote_port})"

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            await self.disconnect()
        except Exception as cleanup_error:
            if exc_val is not None:
                exc_val.add_note(
                    f"Websockets events API disconnect also failed: {cleanup_error}"
                )
                return
            raise

    # The REST API object is taken rather than a credential because the handshake's
    # credential is a ticket, and a ticket is single use: it authenticates exactly one
    # handshake and is spent the moment the server redeems it. Minting it here, from the
    # REST API, is what makes that safe by construction. Were the ticket passed in, the
    # caller would hold a value that is only good for one connection, and any second
    # `connect` call (a reconnect after a dropped connection, a session reconnecting after
    # the server restarts) that reused it would be refused by the server, which presents as
    # an intermittent server side fault rather than as the client error it is. The ticket
    # below is therefore a local and never an attribute: there is nothing to reuse.
    async def connect(self, rest_api: RestAPI | None = None) -> None:
        """Connect to the events websocket and start receiving events.

        A single-use ticket is minted from the `RestAPI` for the handshake. Any
        state left by an earlier failed connection is discarded first, so a new
        connection starts with no subscriptions and no handlers.

        Requires the `USE_EVENTS_WEBSOCKET` permission.

        Args:
            rest_api: Source of the ticket. Defaults to the `RestAPI` given to
                the constructor. An override applies only to this connection.

        Raises:
            WebsocketsAPIAlreadyConnectedError: If already connected.
            ValueError: If no `RestAPI` was given here or to the constructor.
            WebsocketsAPIFailedToObtainTicketError: If the ticket could not be
                obtained, for example because the `RestAPI` is not logged in.
            WebsocketsAPITicketRejectedError: If the server rejected the
                handshake's ticket (expired, already spent, or the user lacks
                the permission).
            WebsocketsAPIFailedToConnectError: If the connection could not be
                made, or not within 10 seconds. This includes a certificate
                that is not trusted and a `tls_ca_file` that cannot be loaded.
        """
        if self.connected:
            raise WebsocketsAPIAlreadyConnectedError
        resolved_rest_api = rest_api if rest_api is not None else self._rest_api
        if resolved_rest_api is None:
            raise ValueError(
                "A RestAPI instance must be provided to WebsocketsEventsAPI(...) "
                "or passed to connect(rest_api=...)."
            )
        # A connection that failed is marked disconnected but keeps its socket, tasks
        # and handlers until disconnect(). Dispose of them first: the old dispatcher would
        # race the new one for the queue, and the old handlers would keep their event
        # types from being subscribed to on the new connection, which starts with none.
        if self._has_connection_state():
            try:
                await self.disconnect()
            # Closing the failed socket can fail in turn; disconnect() clears the rest
            # regardless, and the new connection does not depend on the old socket.
            except OSError:
                pass

        ticket = await self._issue_ticket(rest_api=resolved_rest_api)
        query_string = urllib.parse.urlencode({_TICKET_QUERY_PARAMETER: ticket})

        scheme = "wss" if self.use_tls else "ws"

        try:
            self._websocket = await websockets.connect(
                f"{scheme}://{self.remote_host}:{self.remote_port}/api/ws/events?{query_string}",
                ssl=(
                    ssl.create_default_context(cafile=self.tls_ca_file)
                    if self.use_tls
                    else None
                ),
                open_timeout=10,
                # The server is trusted, and an event can hold a whole file.
                max_size=None,
                # REST requests do not use the system's proxy either.
                proxy=None,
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
        self._ended.clear()
        self._terminal_error = None
        self._failed = False
        self.running = True
        self._websocket_message_handler_task = asyncio.create_task(
            self._websocket_message_handler_loop()
        )
        self._dispatcher_task = asyncio.create_task(self._dispatch_events())

    def _has_connection_state(self) -> bool:
        return bool(
            self._websocket is not None
            or self._websocket_message_handler_task is not None
            or self._dispatcher_task is not None
            or self._event_handlers
        )

    async def disconnect(self) -> None:
        """Close the connection, stop receiving and discard all event handlers.

        Safe to call when disconnected. If the connection already failed,
        `wait_until_disconnected()` still reports that failure after cleanup.
        """
        async with self._close_lock:
            self._terminate(
                WebsocketsEventsReceiverError("The connection was closed."),
                failed=False,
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

    async def wait_until_disconnected(self) -> None:
        """Wait until the connection ends.

        Returns normally when the client closes the connection itself with
        `disconnect()`, and raises when the connection fails.

        Raises:
            WebsocketsEventsAccessRevokedError: If the server closed the connection
                because the session or its `USE_EVENTS_WEBSOCKET` permission was
                revoked.
            WebsocketsEventsConnectionLostError: If the connection to the server
                dropped or the server closed it for any other reason.
            WebsocketsEventsReceiverError: If the connection failed otherwise: the
                receiver or dispatcher stopped, a control exchange was cancelled,
                or the server sent a frame that did not validate. The underlying
                error, such as `InvalidServerWebsocketAPIResponseError`, is its
                `__cause__`.
        """
        await self._ended.wait()
        if self._failed:
            raise self._terminal_error

    def _terminate(self, error: Exception, *, failed: bool = True) -> None:
        self.connected = False
        self.running = False
        # Whichever ends the connection first decides: a close after a failure still
        # reports the failure.
        if self._terminal_error is None:
            self._terminal_error = error
            self._failed = failed
        self._ended.set()
        if self._pending_response is not None and not self._pending_response.done():
            self._pending_response.set_exception(self._terminal_error)

    async def subscribe_to_event(
        self,
        event_type: str,
        event_handler: EventHandler,
    ) -> None:
        """Subscribe a handler to one event type.

        Registering the same handler twice calls it twice per event.
        The same errors apply as for `subscribe_to_events()`.
        """
        await self.subscribe_to_events({event_type: event_handler})

    async def unsubscribe_from_event(
        self,
        event_type: str,
        event_handler: EventHandler | None,
    ) -> None:
        """Unsubscribe a handler, or every handler, from one event type.

        Pass a handler to remove one registration or `None` to remove all
        handlers for this event type. The same errors apply as for
        `unsubscribe_from_events()`.
        """
        await self.unsubscribe_from_events({event_type: event_handler})

    async def subscribe_to_events(
        self,
        event_handlers: dict[str, EventHandler],
    ) -> None:
        """Subscribe handlers to event types.

        Only the first handler for an event type requires a server subscription.
        Handlers run in registration order, once per registration. A handler
        can receive events before this call returns. If the server rejects the
        request, the client rolls back all registrations made by this call.

        Args:
            event_handlers: Maps an event type to the handler to add for it.
                An empty dict does nothing.

        Raises:
            WebsocketsAPINotConnectedError: If not connected.
            WebsocketsEventsReceiverError: If the connection failed during the
                exchange.
            WebsocketsEventsErrorResponseError: If the server rejected the
                subscription, for example for an unknown event type or one that the
                user's role cannot read.
        """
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

    async def subscribe_to_permitted_events(
        self,
        event_handlers: dict[str, EventHandler],
    ) -> dict[str, EventHandler]:
        """Subscribe handlers to the event types that the user's role can read.

        Works like `subscribe_to_events()`, but leaves out the event types that the
        server forbids instead of raising an error for them.

        Args:
            event_handlers: Maps an event type to the handler to add for it.
                An empty dict does nothing.

        Returns:
            The entries of `event_handlers` that were subscribed.

        Raises:
            WebsocketsAPINotConnectedError: If not connected.
            WebsocketsEventsReceiverError: If the connection failed during the
                exchange.
            WebsocketsEventsErrorResponseError: If the server rejected the
                subscription for another reason, such as an unknown event type.
        """
        try:
            await self.subscribe_to_events(event_handlers)
            return event_handlers
        except WebsocketsEventsErrorResponseError as exc:
            forbidden_events = _forbidden_events(exc)
        permitted_handlers = {
            event_type: event_handler
            for event_type, event_handler in event_handlers.items()
            if event_type not in forbidden_events
        }
        await self.subscribe_to_events(permitted_handlers)
        return permitted_handlers

    async def update_permitted_subscriptions(
        self,
        event_handlers: dict[str, EventHandler],
        subscribed: dict[str, EventHandler],
    ) -> dict[str, EventHandler]:
        """Bring subscriptions up to date after the user's permissions changed.

        Subscribes the handlers whose event types the user's role can now read, and
        unsubscribes those that it no longer can. The other subscriptions continue
        without missing an event. The server sends `USER_UPDATED` when the permissions
        change.

        Args:
            event_handlers: The handlers wanted, as given to
                `subscribe_to_permitted_events()`.
            subscribed: What that method, or the last call of this one, returned.

        Returns:
            The entries of `event_handlers` that are now subscribed.

        Raises:
            The same errors as `subscribe_to_permitted_events()`.
        """
        if not event_handlers:
            return {}
        # Asks about every event: the server keeps a subscription whose permission is
        # gone, and only stops sending its events.
        forbidden_events: set[str] = set()
        try:
            await self._send_and_recv_message(
                action="subscribe", events=list(event_handlers)
            )
        except WebsocketsEventsErrorResponseError as exc:
            forbidden_events = _forbidden_events(exc)
        await self.unsubscribe_from_events(
            {
                event_type: event_handler
                for event_type, event_handler in subscribed.items()
                if event_type in forbidden_events
            }
        )
        permitted_handlers = {
            event_type: event_handler
            for event_type, event_handler in event_handlers.items()
            if event_type not in forbidden_events
        }
        await self.subscribe_to_events(
            {
                event_type: event_handler
                for event_type, event_handler in permitted_handlers.items()
                if event_type not in subscribed
            }
        )
        return permitted_handlers

    async def unsubscribe_from_events(
        self,
        event_handlers: dict[str, EventHandler | None],
    ) -> None:
        """Unsubscribe handlers from event types.

        Passing a handler removes one registration. When connected, the client
        asks the server to unsubscribe from each type left without handlers.
        It processes all entries before raising the first error. The client
        keeps local changes even if the server rejects the request.

        Args:
            event_handlers: Maps an event type to the handler to remove, or to
                `None` to remove all of its handlers. An empty dict does
                nothing.

        Raises:
            EventTypeNotSubscribedError: If an event type has no handlers.
            EventHandlerNotSubscribedError: If the handler given is not
                registered for the event type.
            WebsocketsEventsErrorResponseError: If the server rejected the
                unsubscription.
            WebsocketsEventsReceiverError: If the connection failed during the
                exchange.
        """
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

    async def get_all_events(self) -> list[EventType]:
        """Get every event type the server can emit.

        Asks the server over the connection.

        Returns:
            All event types, whether or not this connection is subscribed.

        Raises:
            WebsocketsAPINotConnectedError: If not connected.
            WebsocketsEventsReceiverError: If the connection failed during the
                exchange.
            WebsocketsEventsErrorResponseError: If the server returned an
                error response.
            InvalidServerWebsocketAPIResponseError: If the response carried no
                event list.
        """
        return await self._get_events(action="get_all_events")

    async def get_subscribed_events(self) -> list[EventType]:
        """Get the event types the server has subscribed this connection to.

        Asks the server over the connection. Raises the same errors as
        `get_all_events()`.

        Returns:
            The event types this connection receives.
        """
        return await self._get_events(action="get_subscribed_events")

    async def get_unsubscribed_events(self) -> list[EventType]:
        """Get the event types the server has not subscribed this connection to.

        Asks the server over the connection. Raises the same errors as
        `get_all_events()`.

        Returns:
            The event types this connection does not receive.
        """
        return await self._get_events(action="get_unsubscribed_events")

    async def _get_events(self, action: str) -> list[EventType]:
        response = await self._send_and_recv_message(action=action)
        if response.data is None:
            raise InvalidServerWebsocketAPIResponseError
        return response.data

    async def get_all_event_handlers(self) -> dict[str, list[EventHandler]]:
        """Get the handlers registered on this client, grouped by event type.

        Local state only; the server is not contacted.

        Returns:
            The client's live mapping of event type to its handlers in call
            order, not a copy. Event types without handlers are absent.
        """
        return self._event_handlers

    async def get_event_handlers_by_event_type(
        self,
        event_type: str,
    ) -> list[EventHandler]:
        """Get the handlers registered for one event type.

        Local state only; the server is not contacted.

        Returns:
            The client's live list of handlers for the event type, in call
            order, not a copy.

        Raises:
            InvalidEventTypeError: If the event type has no handlers.
        """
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
    # A response that is not a ticket fails validation in the REST API, which raises a
    # `RestAPIProtocolError`.
    async def _issue_ticket(self, rest_api: RestAPI) -> str:
        try:
            ticket_response = await rest_api.issue_websocket_ticket()
        except (RestAPIError, ClientError) as exc:
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=str(exc),
            ) from exc
        return ticket_response.ticket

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
    ) -> SuccessResponseMessageModel:
        async with self._request_lock:
            if not self.connected or not self.running:
                if self._failed:
                    raise self._terminal_error
                raise WebsocketsAPINotConnectedError()
            pending = asyncio.get_running_loop().create_future()
            self._pending_response = pending
            try:
                await self._send_message(action=action, events=events)
                response = await pending
            except asyncio.CancelledError as exc:
                # Without correlation IDs a cancelled exchange makes later replies ambiguous.
                if self.connected:
                    self._terminate(
                        WebsocketsEventsReceiverError(
                            "A control exchange was cancelled."
                        )
                    )
                    try:
                        await self.disconnect()
                    except Exception as cleanup_error:
                        exc.add_note(f"Websocket cleanup also failed: {cleanup_error}")
                raise
            except (ConnectionClosed, OSError) as exc:
                error = self._connection_failure(exc)
                self._terminate(error)
                try:
                    await self.disconnect()
                except Exception as cleanup_error:
                    error.add_note(f"Websocket cleanup also failed: {cleanup_error}")
                raise error from exc
            finally:
                if not pending.done():
                    pending.cancel()
                elif not pending.cancelled():
                    pending.exception()
                self._pending_response = None
            if not response.success:
                raise WebsocketsEventsErrorResponseError(errors=response.errors)
            return response

    def _connection_failure(
        self, exception: ConnectionClosed | OSError
    ) -> WebsocketsEventsReceiverError:
        # The close frame or OS error is framing-level detail that means nothing to an
        # operator, so it is kept on __cause__ and in the debug log, not in the message.
        self._logger.debug("Websocket connection failed: {!r}", exception)
        if (
            isinstance(exception, ConnectionClosed)
            and exception.rcvd is not None
            and exception.rcvd.code == _POLICY_VIOLATION_CLOSE_CODE
        ):
            error = WebsocketsEventsAccessRevokedError()
        else:
            error = WebsocketsEventsConnectionLostError()
        error.__cause__ = exception
        return error

    @staticmethod
    def _decode_message(raw_message: str | bytes) -> ServerMessageModel:
        try:
            return _server_message_adapter.validate_json(raw_message)
        except ValidationError as exc:
            raise InvalidServerWebsocketAPIResponseError from exc

    async def _websocket_message_handler_loop(self) -> None:
        try:
            while True:
                message = self._decode_message(await self._websocket.recv())
                self._logger.debug("Received message: {}", message)
                if message.type == "response":
                    pending = self._pending_response
                    if pending is None or pending.done():
                        raise InvalidServerWebsocketAPIResponseError
                    pending.set_result(message)
                else:
                    handlers = tuple(self._event_handlers.get(message.event_type, ()))
                    self._event_messages.put_nowait((message, handlers))
        except asyncio.CancelledError:
            if self._terminal_error is None:
                self._terminate(
                    WebsocketsEventsReceiverError("The receiver was cancelled.")
                )
            raise
        except (ConnectionClosed, OSError) as exc:
            self._terminate(self._connection_failure(exc))
        except Exception as exc:
            error = WebsocketsEventsReceiverError(str(exc))
            error.__cause__ = exc
            self._terminate(error)
        finally:
            self.running = False

    async def _dispatch_events(self) -> None:
        # A dispatcher that a reconnect has replaced (one that was running the handler
        # that reconnected, which disconnect() cannot cancel) stops at its next turn rather
        # than compete with its successor for the new connection's events.
        def is_current() -> bool:
            return self._dispatcher_task is asyncio.current_task()

        try:
            while self.connected and is_current():
                message, handlers = await self._event_messages.get()
                for handler in handlers:
                    if not is_current():
                        break
                    if handler not in self._event_handlers.get(message.event_type, ()):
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
            if self.connected and is_current():
                self._terminate(
                    WebsocketsEventsReceiverError("The event dispatcher stopped.")
                )

    def _report_callback_error(
        self, message: EventMessageModel, error: BaseException
    ) -> None:
        self.callback_error = error
        self._logger.error(
            "Event callback failed for {}: {}", message.event_type, error
        )
