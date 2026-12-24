import pathlib
import uuid

from pydantic import ConfigDict

from consortium.framework._core.extensions import (
    ExtensionMetadata,
    ExtensionMetadataModel,
    ExtensionServicesMixin,
)
from consortium.framework._core.utils import resolve_extension_filepath
from consortium.framework.agents.base_agent_capability import BaseAgentCapability
from consortium.framework.framework_exceptions.agent_handlers_framework_exceptions import (
    DuplicateAgentCapabilityNameError,
    EmptyAgentTypeNameError,
)


class _AgentHandlerMetadataModel(ExtensionMetadataModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    agent_type: str
    capabilities: set[type[BaseAgentCapability]]


class BaseAgentHandler(ExtensionServicesMixin, ExtensionMetadata):
    """Base class for agent handlers, which run the tasks of one type of agent.

    An agent handler owns an agent type and the capabilities the server runs for agents
    of that type. Agent templates build the agents, and name the agent type of the
    handler that runs their tasks. Several templates can share one handler, so agents
    built in different ways can speak the same protocol without repeating its
    capabilities.

    Attributes:
        agent_handler_id: Unique identifier for this agent handler instance, generated
            as a UUID4.
        agent_type: Name of the agent type this handler runs tasks for. Agents register
            with it and agent templates refer to it. Required, must be non-empty, and
            only one loaded handler can own it.
        capabilities: The capability classes agents of this type can be tasked with.
            Declared as a set at the class level; converted to a name-keyed dict at
            class definition time.
        root_directory: Filesystem path to the project directory containing this agent
            handler's source code.
        services: Namespace providing programmatic access to server-level framework
            services.
    """

    _extension_metadata_model = _AgentHandlerMetadataModel

    agent_type: str
    capabilities: set[type[BaseAgentCapability]] | None = None

    def __init__(self):
        self.agent_handler_id: uuid.UUID = uuid.uuid4()

        super().__init__()

    def __init_subclass__(cls, **kwargs):
        cls.capabilities = cls.capabilities or set()
        cls.root_directory = pathlib.Path(
            resolve_extension_filepath(cls),
        ).parents[0]

        cls._validate_metadata()

        if not cls.agent_type:
            raise EmptyAgentTypeNameError(agent_handler_str=cls.name)

        # Remap the capabilities to a dictionary for easier access by name.
        capabilities = {}
        for capability in cls.capabilities:
            if capability.name in capabilities:
                raise DuplicateAgentCapabilityNameError(
                    agent_handler_str=cls.name,
                    agent_capability_name=capability.name,
                )
            capabilities[capability.name] = capability
        cls.capabilities = capabilities

        super().__init_subclass__(**kwargs)

    def __str__(self) -> str:
        return f"'{self.name}' ({self.agent_handler_id})"

    def __repr__(self) -> str:
        return (
            f"AgentHandler("
            f"agent_handler_id={self.agent_handler_id!r}, "
            f"label={self.label!r}, "
            f"name={self.name!r}, "
            f"description={self.description!r}, "
            f"version={self.version!r}, "
            f"compatible_framework_version={self.compatible_framework_version!r}, "
            f"authors={self.authors!r}, "
            f"extension_dependencies={self.extension_dependencies!r}, "
            f"third_party_dependencies={self.third_party_dependencies!r}, "
            f"agent_type={self.agent_type!r}, "
            f"capabilities={self.capabilities!r}"
            f")"
        )
