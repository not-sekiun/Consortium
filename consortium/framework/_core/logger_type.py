from enum import StrEnum


# Provide a custom logger type to color mapping. So that we can specially highlight log
# lines in the colored terminal output for loggers that are logging from specific
# objects in the framework (this is typically all the user created objects).
class LoggerType(StrEnum):
    LISTENER_LOGGER = "LISTENER_LOGGER"
    AGENT_LOGGER = "AGENT_LOGGER"
    AGENT_TASK_LOGGER = "AGENT_TASK_LOGGER"
    AGENT_GENERATOR_LOGGER = "AGENT_GENERATOR_LOGGER"
    EVENT_HOOK_LOGGER = "EVENT_HOOKS_LOGGER"
    PLUGIN_LOGGER = "PLUGIN_LOGGER"
    REST_API_LOGGER = "REST_API_LOGGER"
    WEBSOCKET_EVENTS_API_LOGGER = "WEBSOCKET_EVENTS_API_LOGGER"
    SERVICE_LOGGER = "SERVICE_LOGGER"
    SERVER_LOGGER = "SERVER_LOGGER"
