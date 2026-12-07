import asyncio
import json
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import WebSocket, WebSocketDisconnect, status
from loguru import logger
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)
from pydantic_core import ErrorDetails, PydanticCustomError

from consortium.framework._core.utils import _format_validation_error_location
from consortium.framework.event_hooks._event import Event
from consortium.framework.event_hooks.event_type import EventType
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.objects.user_objects import User
from consortium.server.services.events_service import EventsService
from consortium.server.utils import log_and_propagate_error_on_service_method

if TYPE_CHECKING:
    from consortium.server.services.authorization_service import AuthorizationService
    from consortium.server.services.users_service import UsersService


# Wire contract for client action messages over the events websocket. Unknown fields are
# forbidden so actions that take no `events` field reject unexpected payload keys.
class _BaseClientActionMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Event strings stay unvalidated here so unknown event types return per-event errors.
class _EventsActionMessage(_BaseClientActionMessage):
    events: list[str]

    @field_validator("events")
    @classmethod
    def validate_unique_events(cls, events: list[str]) -> list[str]:
        if len(events) != len(set(events)):
            raise PydanticCustomError(
                "duplicate_event_types",
                "Event types must not contain duplicates",
            )
        return events


class _SubscribeActionMessage(_EventsActionMessage):
    action: Literal["subscribe"]


class _UnsubscribeActionMessage(_EventsActionMessage):
    action: Literal["unsubscribe"]


class _GetSubscribedEventsActionMessage(_BaseClientActionMessage):
    action: Literal["get_subscribed_events"]


class _GetUnsubscribedEventsActionMessage(_BaseClientActionMessage):
    action: Literal["get_unsubscribed_events"]


class _GetAllEventsActionMessage(_BaseClientActionMessage):
    action: Literal["get_all_events"]


_ClientActionMessage = Annotated[
    _SubscribeActionMessage
    | _UnsubscribeActionMessage
    | _GetSubscribedEventsActionMessage
    | _GetUnsubscribedEventsActionMessage
    | _GetAllEventsActionMessage,
    Field(discriminator="action"),
]

_client_action_message_adapter: TypeAdapter[_ClientActionMessage] = TypeAdapter(
    _ClientActionMessage,
)


class _ErrorResponseErrorCodes(StrEnum):
    INVALID_MESSAGE_FORMAT_ERROR = "INVALID_MESSAGE_FORMAT_ERROR"
    INVALID_EVENT_TYPE_ERROR = "INVALID_EVENT_TYPE_ERROR"


class _ConnectionRevoked(Exception):
    pass


def _success_response(
    message: str,
    data: Any | None = None,
) -> dict[str, Any]:
    return {
        "type": "response",
        "success": True,
        "message": message,
        "data": data,
    }


def _error_item(
    code: _ErrorResponseErrorCodes,
    message: str,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "detail": detail,
    }


def _errors_response(
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "type": "response",
        "success": False,
        "errors": errors,
    }


def _format_validation_error_cause(error: ErrorDetails) -> str:
    # Pydantic prefixes tagged-union error paths with the matched tag; drop it so the
    # path matches the flat message the client sent.
    location = _format_validation_error_location(location=error["loc"][1:])
    if not location:
        return f"{error['msg']}."
    return f"`{location}`: {error['msg']}."


def _validation_error_response(
    validation_error: ValidationError,
) -> dict[str, Any]:
    errors = validation_error.errors()
    causes = " ".join(_format_validation_error_cause(error=error) for error in errors)
    return _errors_response(
        errors=[
            _error_item(
                code=_ErrorResponseErrorCodes.INVALID_MESSAGE_FORMAT_ERROR,
                message=f"Failed to process the client's action message. {causes}",
                detail={"validation_errors": errors},
            ),
        ],
    )


_INVALID_JSON_RESPONSE = _errors_response(
    errors=[
        _error_item(
            code=_ErrorResponseErrorCodes.INVALID_MESSAGE_FORMAT_ERROR,
            message=(
                "Failed to process the client's action message. The "
                "message must be a text frame containing valid JSON."
            ),
        ),
    ],
)


def _validate_event_types(
    events: list[str],
    action_verb: str,
) -> list[dict[str, Any]]:
    possible_events = set(EventType)
    return [
        _error_item(
            code=_ErrorResponseErrorCodes.INVALID_EVENT_TYPE_ERROR,
            message=(
                f"Failed to {action_verb} event. The provided event "
                f"type '{event}' does not exist."
            ),
            detail={"event": event},
        )
        for event in events
        if event not in possible_events
    ]


# One instance per accepted websocket connection. `_enqueue_event` is a bound method of
# this instance, which is what the events service keys its handler registry on, so every
# connection must get its own instance for the keys to stay distinct.
class _EventsWebsocketHandler:
    def __init__(
        self,
        websocket: WebSocket,
        user: User,
        events_service: EventsService,
        users_service: UsersService,
        authorization_service: AuthorizationService,
        service_logger: Any,
    ):
        self._websocket = websocket
        self._user = user
        self._events_service = events_service
        self._users_service = users_service
        self._authorization_service = authorization_service
        self._logger = service_logger
        # Unbounded by design: a client that stops reading will grow this queue in
        # memory rather than blocking event publishers.
        self._outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def _is_authorized(self) -> bool:
        return self._users_service.has_active_session(
            user_id=self._user.user_id,
        ) and self._authorization_service.has_permission(
            role_id=self._user.role.role_id,
            permission=UserPermissions.USE_EVENTS_WEBSOCKET,
        )

    async def _close(self, code: int) -> None:
        try:
            await self._websocket.close(code=code)
        except Exception as exc:
            self._logger.warning(
                "Failed to close revoked events WebSocket connection for {}: {}: {}",
                self._user,
                type(exc).__name__,
                exc,
            )

    def _get_subscribed_events(self) -> list[EventType]:
        return self._events_service.get_event_types_from_registered_event_handler(
            event_handler=self._enqueue_event,
        )

    def _get_unsubscribed_events(self) -> list[str]:
        all_events = self._events_service.get_all_event_types()
        subscribed_events = self._get_subscribed_events()
        return list(set(all_events) - set(subscribed_events))

    # Registered with EventsService. Runs on the publisher's task, so it only enqueues
    # and never touches the websocket directly.
    def _enqueue_event(self, event: Event) -> None:
        self._outbox.put_nowait({"type": "event", **event.to_json()})

    def _handle_subscribe_action(
        self,
        action_message: _SubscribeActionMessage,
    ) -> dict[str, Any]:
        errors = _validate_event_types(
            events=action_message.events,
            action_verb="subscribe to",
        )
        if errors:
            return _errors_response(errors=errors)

        subscribed_events = set(self._get_subscribed_events())
        for event in action_message.events:
            if event not in subscribed_events:
                self._events_service.register_event_handler_to_event_type(
                    event_type=event,
                    event_handler=self._enqueue_event,
                )
        return _success_response(
            message="Successfully subscribed to the provided events.",
        )

    def _handle_unsubscribe_action(
        self,
        action_message: _UnsubscribeActionMessage,
    ) -> dict[str, Any]:
        errors = _validate_event_types(
            events=action_message.events,
            action_verb="unsubscribe from",
        )
        if errors:
            return _errors_response(errors=errors)

        subscribed_events = set(self._get_subscribed_events())
        for event in action_message.events:
            if event in subscribed_events:
                self._events_service.deregister_event_handler_from_event_type(
                    event_type=event,
                    event_handler=self._enqueue_event,
                )
        return _success_response(
            message="Successfully unsubscribed from the provided events.",
        )

    def _handle_action(self, raw_action_message: Any) -> dict[str, Any]:
        try:
            action_message = _client_action_message_adapter.validate_python(
                raw_action_message,
            )
        except ValidationError as exc:
            return _validation_error_response(validation_error=exc)

        match action_message:
            case _GetAllEventsActionMessage():
                return _success_response(
                    message="Successfully retrieved all events.",
                    data=self._events_service.get_all_event_types(),
                )
            case _GetSubscribedEventsActionMessage():
                return _success_response(
                    message="Successfully retrieved subscribed events.",
                    data=self._get_subscribed_events(),
                )
            case _GetUnsubscribedEventsActionMessage():
                return _success_response(
                    message="Successfully retrieved unsubscribed events.",
                    data=self._get_unsubscribed_events(),
                )
            case _SubscribeActionMessage():
                return self._handle_subscribe_action(action_message=action_message)
            case _UnsubscribeActionMessage():
                return self._handle_unsubscribe_action(action_message=action_message)
            case _:
                raise AssertionError(
                    "Invalid events websocket API message was received from "
                    "client. The client's action message was not recognized."
                )

    def _deregister_all_subscriptions(self) -> None:
        for event_type in self._get_subscribed_events():
            self._events_service.deregister_event_handler_from_event_type(
                event_type=event_type,
                event_handler=self._enqueue_event,
            )

    async def _write_loop(self) -> None:
        while True:
            frame = await self._outbox.get()
            if not self._is_authorized():
                raise _ConnectionRevoked
            await self._websocket.send_json(frame)

    async def _read_loop(self) -> None:
        while True:
            try:
                raw_action_message = await self._websocket.receive_json()
            # Text that is not valid JSON raises `JSONDecodeError`; a binary frame
            # raises `KeyError` because starlette reads `text` off a bytes message.
            except json.JSONDecodeError, KeyError:
                if not self._is_authorized():
                    raise _ConnectionRevoked from None
                self._outbox.put_nowait(_INVALID_JSON_RESPONSE)
                continue

            if not self._is_authorized():
                raise _ConnectionRevoked

            self._outbox.put_nowait(
                self._handle_action(raw_action_message=raw_action_message),
            )

    async def run(self) -> None:
        # Re-check after `websocket.accept()` so a revocation that landed during the
        # handshake is caught before entering the receive loop.
        if not self._is_authorized():
            self._logger.info(
                "Closed events WebSocket connection for {} after accept because its "
                "session or permission was revoked during handshake.",
                self._user,
            )
            await self._close(code=status.WS_1008_POLICY_VIOLATION)
            return

        self._logger.info(
            "{} made a WebSocket connection to the events API.",
            self._user,
        )
        try:
            async with asyncio.TaskGroup() as task_group:
                task_group.create_task(self._read_loop())
                task_group.create_task(self._write_loop())
        except* WebSocketDisconnect:
            pass
        except* _ConnectionRevoked:
            # Unsubscribe before awaiting close so new events do not pile into the
            # outbox while a slow transport closes.
            self._deregister_all_subscriptions()
            await self._close(code=status.WS_1008_POLICY_VIOLATION)
        finally:
            self._deregister_all_subscriptions()


class EventsWebsocketService:
    def __init__(
        self,
        events_service: EventsService,
        users_service: UsersService,
        authorization_service: AuthorizationService,
    ):
        self._events_service = events_service
        self._users_service = users_service
        self._authorization_service = authorization_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self):
        return "Events Websocket Service"

    def __repr__(self):
        return "EventsWebsocketService()"

    @log_and_propagate_error_on_service_method
    async def handle_connection(self, websocket: WebSocket, user: User) -> None:
        """Serves an already accepted events websocket connection until it disconnects.

        Runs the receive and write loops for the connection: validates each client
        action message against the events websocket message contract, dispatches it,
        and queues the response for the connection's writer task. Before every send and
        on every receive, the handler verifies that the user's session is still active
        and still holds `USE_EVENTS_WEBSOCKET`; if not, it unsubscribes and closes the
        socket with `1008` without delivering the frame.

        The caller is responsible for authenticating, authorizing and accepting the
        websocket before calling this method.

        Args:
            websocket: An accepted websocket connection to serve.
            user: The authenticated user the connection belongs to.
        """
        handler = _EventsWebsocketHandler(
            websocket=websocket,
            user=user,
            events_service=self._events_service,
            users_service=self._users_service,
            authorization_service=self._authorization_service,
            service_logger=self._logger,
        )
        await handler.run()
