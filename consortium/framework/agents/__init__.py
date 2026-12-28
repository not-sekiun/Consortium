"""The agents framework provides the building blocks for defining agents and the
commands they expose.

An agent's type is a name owned by a
[`BaseAgentHandler`][consortium.framework.agents.BaseAgentHandler], which holds the
[`BaseAgentCapability`][consortium.framework.agents.BaseAgentCapability] commands that
agents of that type support, its own or those of another handler reused through a
[`CapabilityReference`][consortium.framework.agents.CapabilityReference]. Payloads are produced by a
[`BaseAgentGenerator`][consortium.framework.agents.BaseAgentGenerator], configured and
created through a [`BaseAgentTemplate`][consortium.framework.agents.BaseAgentTemplate].
Capabilities communicate with a live agent using the task message models
([`TaskLaunchMessageModel`][consortium.framework.agents.TaskLaunchMessageModel],
[`TaskInputMessageModel`][consortium.framework.agents.TaskInputMessageModel],
[`TaskOutputMessageModel`][consortium.framework.agents.TaskOutputMessageModel]) and
report results as a [`Success`][consortium.framework.agents.Success] or
[`Failure`][consortium.framework.agents.Failure] outcome.
"""

from consortium.api.models.enums import OpSecLevel
from consortium.framework.agents.agent_message_models import (
    Payload,
    RegistrationMessageModel,
    RegistrationResponseMessageModel,
    TaskInputMessageModel,
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.agents.agent_outcomes import Failure, Success
from consortium.framework.agents.base_agent_capability import (
    BaseAgentCapability,
    SupportedOS,
)
from consortium.framework.agents.base_agent_generator import (
    BaseAgentGenerator,
    BaseAgentGeneratorBuildStep,
)
from consortium.framework.agents.base_agent_handler import BaseAgentHandler
from consortium.framework.agents.base_agent_hook import (
    AgentLifecycleEvent,
    BaseAgentHook,
)
from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.agents.capability_reference import CapabilityReference
from consortium.framework.agents.opsec import OpSec
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    PayloadTooLargeError,
)
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityLaunchError,
)
from consortium.framework.signal_exceptions.agent_hooks_signal_exceptions import (
    AgentRegistrationDeniedError,
)

__all__ = [
    "BaseAgentGenerator",
    "BaseAgentGeneratorBuildStep",
    "BaseAgentHandler",
    "BaseAgentHook",
    "AgentLifecycleEvent",
    "AgentRegistrationDeniedError",
    "BaseAgentTemplate",
    "CapabilityReference",
    "SupportedOS",
    "OpSec",
    "OpSecLevel",
    "AgentCapabilityLaunchError",
    "Success",
    "Failure",
    "Payload",
    "PayloadTooLargeError",
    "RegistrationMessageModel",
    "RegistrationResponseMessageModel",
    "TaskLaunchMessageModel",
    "TaskInputMessageModel",
    "TaskOutputMessageModel",
    "BaseAgentCapability",
]
