"""The listeners framework provides the building blocks for defining listeners that
manage connected agents.

A listener is implemented by subclassing
[`BaseListener`][consortium.framework.listeners.BaseListener], which handles the
lifecycle of agents that connect through it (registration, check-ins, task
distribution, and result collection). Listeners are configured and created through a
[`BaseListenerTemplate`][consortium.framework.listeners.BaseListenerTemplate], whose
`listener_type` names the C2 transport protocol they speak. Agent templates declare the
listener types they are compatible with.
Listeners exchange task messages with agents using
[`TaskLaunchMessageModel`][consortium.framework.listeners.TaskLaunchMessageModel],
[`TaskInputMessageModel`][consortium.framework.listeners.TaskInputMessageModel], and
[`TaskOutputMessageModel`][consortium.framework.listeners.TaskOutputMessageModel].
"""

from consortium.framework.agents.agent_message_models import (
    RegistrationMessageModel,
    RegistrationResponseMessageModel,
    TaskInputMessageModel,
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.listeners.base_listener import BaseListener
from consortium.framework.listeners.base_listener_template import BaseListenerTemplate

__all__ = [
    "BaseListener",
    "BaseListenerTemplate",
    "RegistrationMessageModel",
    "RegistrationResponseMessageModel",
    "TaskLaunchMessageModel",
    "TaskOutputMessageModel",
    "TaskInputMessageModel",
]
