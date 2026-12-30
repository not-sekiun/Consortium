import asyncio
import json
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket, WebSocketDisconnect, status
from loguru import logger
from pydantic import JsonValue, TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from consortium.api.models.enums import EventType, UserPermissions
from consortium.api.models.event_models import (
    ClientActionMessageModel,
    ErrorResponseMessageModel,
    EventMessageModel,
    EventsWebsocketErrorCode,
    EventsWebsocketErrorModel,
    GetAllEventsActionMessageModel,
    GetSubscribedEventsActionMessageModel,
    GetUnsubscribedEventsActionMessageModel,
    SubscribeActionMessageModel,
    SuccessResponseMessageModel,
    UnsubscribeActionMessageModel,
)
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.utils import _format_validation_error_location
from consortium.framework.event_hooks._event import Event
from consortium.server.objects.user_objects import User
from consortium.server.services.events_service import EventsService
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)

if TYPE_CHECKING:
    from consortium.server.services.authorization_service import AuthorizationService
    from consortium.server.services.users_service import UsersService


_client_action_message_adapter: TypeAdapter[ClientActionMessageModel] = TypeAdapter(
    ClientActionMessageModel,
)

# The permission to read the object that each event carries, which is the one its REST
# route requires, if it has one. The events of the server itself carry nothing.
_EVENT_PERMISSIONS: dict[EventType, UserPermissions | None] = {
    EventType.SERVER_STARTED: None,
    EventType.SERVER_STOPPING: None,
    EventType.LISTENER_CREATED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_UPDATED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_DELETED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_STARTED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_STOPPED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_CANCELLED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_COMPLETED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_RUNTIME_ERRORED: UserPermissions.READ_LISTENER,
    EventType.LISTENER_FATAL: UserPermissions.READ_LISTENER,
    EventType.AGENT_GENERATOR_CREATED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_UPDATED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_DELETED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_STARTED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_STOPPED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_CANCELLED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_COMPLETED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_RUNTIME_ERRORED: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_GENERATOR_FATAL: UserPermissions.READ_AGENT_GENERATOR,
    EventType.AGENT_REGISTERED: UserPermissions.READ_AGENT,
    EventType.AGENT_CHECKED_IN: UserPermissions.READ_AGENT,
    EventType.AGENT_UPDATED: UserPermissions.READ_AGENT,
    EventType.AGENT_DEREGISTERED: UserPermissions.READ_AGENT,
    EventType.AGENT_DELETED: UserPermissions.READ_AGENT,
    EventType.AGENT_TASKED: UserPermissions.READ_TASK,
    EventType.TASK_COMPLETED: UserPermissions.READ_TASK,
    EventType.TASK_DELETED: UserPermissions.READ_TASK,
    EventType.CHANNEL_OPENED: UserPermissions.USE_CHANNELS_WEBSOCKET,
    EventType.CHANNEL_DISPOSED: UserPermissions.USE_CHANNELS_WEBSOCKET,
    EventType.USER_LOGGED_IN: UserPermissions.READ_USER,
    EventType.USER_UPDATED: UserPermissions.READ_USER,
    EventType.USER_LOGGED_OUT: UserPermissions.READ_USER,
    EventType.PAYLOAD_CREATED: UserPermissions.READ_PAYLOAD,
    EventType.PAYLOAD_UPDATED: UserPermissions.READ_PAYLOAD,
    EventType.PAYLOAD_DELETED: UserPermissions.READ_PAYLOAD,
    EventType.ASSET_CREATED: UserPermissions.READ_ASSET,
    EventType.ASSET_UPDATED: UserPermissions.READ_ASSET,
    EventType.ASSET_DELETED: UserPermissions.READ_ASSET,
    EventType.ARTIFACT_CREATED: UserPermissions.READ_ARTIFACT,
    EventType.ARTIFACT_UPDATED: UserPermissions.READ_ARTIFACT,
    EventType.ARTIFACT_DELETED: UserPermissions.READ_ARTIFACT,
    EventType.CREDENTIAL_CREATED: UserPermissions.READ_CREDENTIAL,
    EventType.CREDENTIAL_UPDATED: UserPermissions.READ_CREDENTIAL,
    EventType.CREDENTIAL_DELETED: UserPermissions.READ_CREDENTIAL,
    EventType.CREDENTIALS_BULK_INGESTED: UserPermissions.READ_CREDENTIAL,
    EventType.STAGE_CREATED: UserPermissions.READ_STAGE,
    EventType.STAGE_UPDATED: UserPermissions.READ_STAGE,
    EventType.STAGE_DELETED: UserPermissions.READ_STAGE,
    EventType.STAGE_SERVED: UserPermissions.READ_STAGE,
    EventType.ENCRYPTION_KEY_CREATED: UserPermissions.READ_ENCRYPTION_KEY,
    EventType.ENCRYPTION_KEY_UPDATED: UserPermissions.READ_ENCRYPTION_KEY,
    EventType.ENCRYPTION_KEY_DELETED: UserPermissions.READ_ENCRYPTION_KEY,
    EventType.ENCRYPTION_PROFILE_CREATED: UserPermissions.READ_ENCRYPTION_PROFILE,
    EventType.ENCRYPTION_PROFILE_UPDATED: UserPermissions.READ_ENCRYPTION_PROFILE,
    EventType.ENCRYPTION_PROFILE_DELETED: UserPermissions.READ_ENCRYPTION_PROFILE,
}

type _ServerFrame = (
    EventMessageModel | SuccessResponseMessageModel | ErrorResponseMessageModel
)


class _ConnectionRevoked(Exception):
    pass


def _success_response(
    message: str,
    data: list[EventType] | None = None,
) -> SuccessResponseMessageModel:
    return SuccessResponseMessageModel(
        type="response",
        success=True,
        message=message,
        data=data,
    )


def _error_item(
    code: EventsWebsocketErrorCode,
    message: str,
    detail: dict[str, JsonValue] | None = None,
) -> EventsWebsocketErrorModel:
    return EventsWebsocketErrorModel(code=code, message=message, detail=detail)


def _errors_response(
    errors: list[EventsWebsocketErrorModel],
) -> ErrorResponseMessageModel:
    return ErrorResponseMessageModel(type="response", success=False, errors=errors)


def _format_validation_error_cause(error: ErrorDetails) -> str:
    # Pydantic prefixes tagged-union error paths with the matched tag; drop it so the
    # path matches the flat message the client sent.
    location = _format_validation_error_location(location=error["loc"][1:])
    if not location:
        return f"{error['msg']}."
    return f"`{location}`: {error['msg']}."


def _validation_error_response(
    validation_error: ValidationError,
) -> ErrorResponseMessageModel:
    errors = validation_error.errors()
    causes = " ".join(_format_validation_error_cause(error=error) for error in errors)
    return _errors_response(
        errors=[
            _error_item(
                code=EventsWebsocketErrorCode.INVALID_MESSAGE_FORMAT_ERROR,
                message=f"Failed to process the client's action message. {causes}",
                # Round-trip through JSON so locations become lists and any non-JSON
                # context values are stringified, as the frame will carry them.
                detail={"validation_errors": json.loads(validation_error.json())},
            ),
        ],
    )


_INVALID_JSON_RESPONSE = _errors_response(
    errors=[
        _error_item(
            code=EventsWebsocketErrorCode.INVALID_MESSAGE_FORMAT_ERROR,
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
) -> list[EventsWebsocketErrorModel]:
    possible_events = set(EventType)
    return [
        _error_item(
            code=EventsWebsocketErrorCode.INVALID_EVENT_TYPE_ERROR,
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
        self._outbox: asyncio.Queue[_ServerFrame] = asyncio.Queue()

    def _is_authorized(self) -> bool:
        return self._users_service.has_active_session(
            user_id=self._user.user_id,
        ) and self._authorization_service.has_permission(
            role_id=self._user.role.role_id,
            permission=UserPermissions.USE_EVENTS_WEBSOCKET,
        )

    def _can_read_event(self, event_type: EventType) -> bool:
        permission = _EVENT_PERMISSIONS[event_type]
        return permission is None or self._authorization_service.has_permission(
            role_id=self._user.role.role_id, permission=permission
        )

    # Everyone hears of changes to their own session, or a role that loses its
    # permissions would not hear that it did.
    def _can_receive_event(self, event: EventMessageModel) -> bool:
        is_own_update = event.event_type is EventType.USER_UPDATED and (
            event.data["user_id"] == str(self._user.user_id)
        )
        return is_own_update or self._can_read_event(event_type=event.event_type)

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
        return self._events_service.get_event_types_of_handler(
            event_handler=self._enqueue_event,
        )

    def _get_unsubscribed_events(self) -> list[EventType]:
        all_events = self._events_service.get_all_event_types()
        subscribed_events = self._get_subscribed_events()
        return list(set(all_events) - set(subscribed_events))

    # Registered with EventsService. Runs on the publisher's task, so it only enqueues
    # and never touches the websocket directly. An event whose data is not JSON fails
    # validation here, which the events service isolates to this handler.
    def _enqueue_event(self, event: Event) -> None:
        self._outbox.put_nowait(EventMessageModel(type="event", **event.to_json()))

    def _handle_subscribe_action(
        self,
        action_message: SubscribeActionMessageModel,
    ) -> _ServerFrame:
        errors = _validate_event_types(
            events=action_message.events,
            action_verb="subscribe to",
        ) or [
            _error_item(
                code=EventsWebsocketErrorCode.FORBIDDEN_EVENT_TYPE_ERROR,
                message=(
                    f"Failed to subscribe to event. The event type '{event}' requires "
                    f"the {_EVENT_PERMISSIONS[EventType(event)]} permission."
                ),
                detail={"event": event},
            )
            for event in action_message.events
            if event != EventType.USER_UPDATED
            and not self._can_read_event(event_type=EventType(event))
        ]
        if errors:
            return _errors_response(errors=errors)

        subscribed_events = set(self._get_subscribed_events())
        for event in action_message.events:
            if event not in subscribed_events:
                self._events_service.register_handler(
                    event_type=event,
                    event_handler=self._enqueue_event,
                )
        return _success_response(
            message="Successfully subscribed to the provided events.",
        )

    def _handle_unsubscribe_action(
        self,
        action_message: UnsubscribeActionMessageModel,
    ) -> _ServerFrame:
        errors = _validate_event_types(
            events=action_message.events,
            action_verb="unsubscribe from",
        )
        if errors:
            return _errors_response(errors=errors)

        subscribed_events = set(self._get_subscribed_events())
        for event in action_message.events:
            if event in subscribed_events:
                self._events_service.deregister_handler(
                    event_type=event,
                    event_handler=self._enqueue_event,
                )
        return _success_response(
            message="Successfully unsubscribed from the provided events.",
        )

    def _handle_action(self, raw_action_message: Any) -> _ServerFrame:
        try:
            action_message = _client_action_message_adapter.validate_python(
                raw_action_message,
            )
        except ValidationError as exc:
            return _validation_error_response(validation_error=exc)

        match action_message:
            case GetAllEventsActionMessageModel():
                return _success_response(
                    message="Successfully retrieved all events.",
                    data=self._events_service.get_all_event_types(),
                )
            case GetSubscribedEventsActionMessageModel():
                return _success_response(
                    message="Successfully retrieved subscribed events.",
                    data=self._get_subscribed_events(),
                )
            case GetUnsubscribedEventsActionMessageModel():
                return _success_response(
                    message="Successfully retrieved unsubscribed events.",
                    data=self._get_unsubscribed_events(),
                )
            case SubscribeActionMessageModel():
                return self._handle_subscribe_action(action_message=action_message)
            case UnsubscribeActionMessageModel():
                return self._handle_unsubscribe_action(action_message=action_message)
            case _:
                raise AssertionError(
                    "Invalid events websocket API message was received from "
                    "client. The client's action message was not recognized."
                )

    def _deregister_all_subscriptions(self) -> None:
        for event_type in self._get_subscribed_events():
            self._events_service.deregister_handler(
                event_type=event_type,
                event_handler=self._enqueue_event,
            )

    async def _write_loop(self) -> None:
        while True:
            frame = await self._outbox.get()
            if not self._is_authorized():
                raise _ConnectionRevoked
            # The role can lose the permission after subscribing.
            if isinstance(frame, EventMessageModel) and not self._can_receive_event(
                event=frame
            ):
                continue
            text = json.dumps(frame.model_dump(mode="json"), ensure_ascii=False)
            # Names and the data of extensions can hold text that UTF-8 cannot encode,
            # which would end the connection.
            await self._websocket.send_text(text.encode("utf-8", "replace").decode())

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
        socket with `1008` without delivering the frame. An event also requires the
        permission to read the object it carries: subscribing without it is an error, and
        the event is left out if the role loses it later.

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
