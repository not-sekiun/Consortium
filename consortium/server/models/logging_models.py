from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

from consortium.server.models.config_path_types import ProjectPath


class LoggingConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    level: Literal[
        "TRACE",
        "DEBUG",
        "INFO",
        "SUCCESS",
        "WARNING",
        "ERROR",
        "CRITICAL",
    ] = "INFO"
    log_file: ProjectPath | None = None
    rotation: str | int | None = None
    retention: str | int | None = 1
    # When true, session diagnostics passed through LoggingService.secret() (such as
    # session ids) are logged in the clear instead of masked. Passwords and password
    # hashes are never logged either way. Intended for local debugging only.
    log_secrets: bool = False
    # When true, tracebacks in the logs show the values of the variables on each line and
    # the values given to a failed database query, which can include passwords. Intended
    # for local debugging only.
    log_traceback_variables: bool = False


# Provide a custom logger type to color mapping. So that we can specially highlight log
# lines in the colored terminal output for loggers that are logging from specific
# objects in the framework (this is typically all the user created objects).
class LoggerType(StrEnum):
    LISTENER_LOGGER = "LISTENER_LOGGER"
    AGENT_LOGGER = "AGENT_LOGGER"
    AGENT_TASK_LOGGER = "AGENT_TASK_LOGGER"
    GENERATOR_LOGGER = "GENERATOR_LOGGER"
    EVENT_HOOK_LOGGER = "EVENT_HOOKS_LOGGER"
    PLUGIN_LOGGER = "PLUGIN_LOGGER"
    REST_API_LOGGER = "REST_API_LOGGER"
    WEBSOCKET_EVENTS_API_LOGGER = "WEBSOCKET_EVENTS_API_LOGGER"
    SERVICE_LOGGER = "SERVICE_LOGGER"
    SERVER_LOGGER = "SERVER_LOGGER"
