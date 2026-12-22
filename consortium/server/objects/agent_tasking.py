import copy
from typing import TYPE_CHECKING

from pydantic import JsonValue

from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionValueValidationError as OptionValueValidationFrameworkError,
)
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError as OptionValueValidationSignalError,
)
from consortium.server.exceptions.object_exceptions.agent_object_exceptions import (
    AgentCapabilityNotFoundError,
    AgentCapabilityOptionNotFoundError,
    AgentCapabilityOptionValueValidationError,
    AgentCapabilityValidatingFunctionError,
    MissingRequiredAgentCapabilityOptionError,
)

if TYPE_CHECKING:
    from consortium.framework.agents import BaseAgentCapability
    from consortium.server.objects.agent_objects import Agent


# Turns a command and its arguments into the capability to run and its complete argument
# set, or raises the object error saying why the tasking is invalid. The arguments passed
# in are never mutated.
def resolve_tasking(
    agent: Agent,
    command: str,
    arguments: dict[str, JsonValue],
) -> tuple[type[BaseAgentCapability], dict[str, JsonValue]]:
    if command not in agent._agent_handler.capabilities:
        raise AgentCapabilityNotFoundError(
            command=command,
            agent_str=str(agent),
            agent_type_str=agent.agent_type,
        )

    agent_capability = agent._agent_handler.capabilities[command]

    # Check for missing required options before filling in defaults, so that a
    # required option with default_value=None is caught rather than silently
    # accepted. This mirrors the ordering the listener and agent template option
    # resolution uses.
    for option_name, option in agent_capability.options.items():
        if option.required and option_name not in arguments:
            raise MissingRequiredAgentCapabilityOptionError(
                agent_str=str(agent),
                agent_capability_name=agent_capability.name,
                option_name=option_name,
            )

    # Fill in default option values for options that were not provided in the
    # arguments dictionary. For options that do not have a default value
    # they fill in as `None`. Copied, as a validating function or the capability may
    # change them.
    resolved_arguments: dict[str, JsonValue] = copy.deepcopy(arguments)
    for option_name, option in agent_capability.options.items():
        if option_name not in resolved_arguments:
            resolved_arguments[option_name] = copy.deepcopy(option.default_value)

    # Validate entire constructed argument set.
    for option_name, value in resolved_arguments.items():
        if option_name not in agent_capability.options:
            raise AgentCapabilityOptionNotFoundError(
                command=agent_capability.name,
                option_name=option_name,
                agent_str=str(agent),
                agent_type_str=agent.agent_type,
            )
        try:
            option = agent_capability.options[option_name]
            # Allow `None` only for optional options without a concrete default
            if value is None and not option.required and option.default_value is None:
                continue
            option.validate_value(value)
        except OptionValueValidationFrameworkError as exc:
            raise AgentCapabilityOptionValueValidationError(
                option_name=option_name,
                option_value=value,
                agent_str=str(agent),
                error_message=str(exc),
                detail=exc.detail,
            ) from None

    # Run validation function on the entire set of arguments if one was provided.
    if agent_capability.validating_function:
        try:
            agent_capability.validating_function(resolved_arguments)
        except OptionValueValidationSignalError as exc:
            raise AgentCapabilityValidatingFunctionError(
                agent_str=str(agent),
                command=agent_capability.name,
                error_message=exc.message,
                detail=exc.detail,
            ) from None

    return agent_capability, resolved_arguments
