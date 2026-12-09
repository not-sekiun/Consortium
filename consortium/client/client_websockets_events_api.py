"""The REPL's events websocket: `consortium.api.events.WebsocketsEventsAPI` with JSON
event handlers.

Temporary adapter. Frames are still validated against the wire models, but REPL event
handlers receive each event as its JSON dict, and the REPL's REST API (see
`consortium.client.client_rest_api`) returns the ticket as a dict. This module is
deleted once the REPL is migrated to the typed models.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import ClientError

from consortium.api.events import WebsocketsEventsAPI as _TypedWebsocketsEventsAPI
from consortium.api.exceptions import (
    RestAPIError,
    WebsocketsAPIFailedToObtainTicketError,
)
from consortium.api.models.event_models import EventMessageModel
from consortium.client.client_rest_api import RestAPI

# A REPL event handler is any coroutine function taking the event message as JSON.
EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class WebsocketsEventsAPI(_TypedWebsocketsEventsAPI):
    def _handler_argument(self, message: EventMessageModel) -> dict[str, Any]:
        return message.model_dump(mode="json")

    async def _issue_ticket(self, rest_api: RestAPI) -> str:  # type: ignore[override]
        try:
            ticket_response = await rest_api.issue_websocket_ticket()
        except (RestAPIError, ClientError) as exc:
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=str(exc),
            ) from exc

        try:
            return ticket_response["ticket"]  # type: ignore[index]
        except KeyError, TypeError:
            raise WebsocketsAPIFailedToObtainTicketError(
                error_message=(
                    "The server did not return a ticket. The server is likely not a "
                    "valid Consortium server instance."
                ),
            ) from None
