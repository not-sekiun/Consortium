from pydantic import BaseModel


class WebsocketTicketModel(BaseModel):
    """Single-use ticket for the events WebSocket.

    `time_to_live_seconds` is the redemption window from issuance. It does
    not limit the lifetime of an established connection.
    """

    ticket: str
    time_to_live_seconds: int
