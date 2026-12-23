"""Asynchronous REST and WebSocket clients and their shared Pydantic models.

Import `RestAPI` from `consortium.api.rest` and `WebsocketsEventsAPI` from
`consortium.api.events`. Transport logging is disabled by default. To enable
it, call `logger.enable("consortium.api")` on the Loguru logger after import.
"""

from loguru import logger

logger.disable("consortium.api")
