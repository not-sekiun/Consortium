from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict


class LoggingConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Literal[
        "TRACE",
        "DEBUG",
        "INFO",
        "SUCCESS",
        "WARNING",
        "ERROR",
        "CRITICAL",
    ] = "INFO"
    log_file: str | None = None
    rotation: str | int | None = None
    retention: str | int | None = 1
    colorize: bool = True
    # When true, tracebacks in the logs show the values of the variables on each line,
    # which can include passwords. Intended for local debugging only.
    log_traceback_variables: bool = False


class LoggerType(StrEnum):
    CLIENT_REST_API_LOGGER = "CLIENT_REST_API_LOGGER"
    CLIENT_WEBSOCKETS_EVENTS_API_LOGGER = "CLIENT_WEBSOCKETS_EVENTS_API_LOGGER"
    CLIENT_INTERPRETER_LOGGER = "CLIENT_INTERPRETER_LOGGER"
    CLIENT_SESSIONS_SERVICE = "CLIENT_SESSIONS_SERVICE"
    CLIENT_SESSION_LOGGER = "CLIENT_SESSION_LOGGER"
