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
from consortium.framework.agents.base_agent_hook import BaseAgentHook
from consortium.framework.agents.capability_reference import CapabilityReference
from consortium.framework.framework_exceptions.agent_handlers_framework_exceptions import (
    DuplicateAgentCapabilityNameError,
    DuplicateAgentHookNameError,
    EmptyAgentTypeNameError,
    UndeclaredCapabilityReferenceDependencyError,
)
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionConfigurationParameterTypeError,
)


class _AgentHandlerMetadataModel(ExtensionMetadataModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    agent_type: str | None
    capabilities: set[type[BaseAgentCapability] | CapabilityReference]
    hooks: list[type[BaseAgentHook]]


class BaseAgentHandler(ExtensionServicesMixin, ExtensionMetadata):
    """Base class for handlers that own an agent type or just share capabilities.

    A handler with an agent type provides the capabilities the server runs for agents
    of that type. Agent templates build the agents, and name the agent type of the
    handler that runs their tasks. Several templates can share one handler, so agents
    built in different ways can speak the same protocol without repeating its
    capabilities.

    Attributes:
        agent_handler_id: Unique identifier for this agent handler instance, generated
            as a UUID4.
        agent_type: Required. A non-empty type name or `None` for a handler that only
            shares capabilities. Agents register with the name and agent templates
            refer to it. Only one loaded handler can own a given name.
        capabilities: A set of capability classes and `CapabilityReference` objects.
            At class definition time this becomes a name-keyed dict of the handler's
            own capability classes. Referenced classes are added to the instance's
            dict when the handler loads, after `__init__`.
        capability_references: A frozenset of the references declared in `capabilities`,
            collected at class definition time.
        hooks: An ordered list of `BaseAgentHook` subclasses that run on agent
            lifecycle events for agents owned by this handler. Normalized to an
            immutable tuple at class definition time.
        root_directory: Filesystem path to the project directory containing this agent
            handler's source code.
        services: Namespace providing programmatic access to server-level framework
            services.
    """

    _extension_metadata_model = _AgentHandlerMetadataModel

    agent_type: str | None
    capabilities: set[type[BaseAgentCapability] | CapabilityReference] | None = None
    hooks: list[type[BaseAgentHook]] | tuple[type[BaseAgentHook], ...] | None = None

    def __init__(self):
        self.agent_handler_id: uuid.UUID = uuid.uuid4()

        super().__init__()

    def __init_subclass__(cls, **kwargs):
        # A subclass inherits what its base class declared in the form it was remapped to
        # below, so put it back together.
        if "capabilities" not in vars(cls) and isinstance(cls.capabilities, dict):
            cls.capabilities = (
                set(cls.capabilities.values()) | cls.capability_references
            )
        cls.capabilities = cls.capabilities or set()
        if "hooks" not in vars(cls) and isinstance(cls.hooks, tuple):
            cls.hooks = list(cls.hooks)
        if cls.hooks is None:
            cls.hooks = []
        # Reject unordered collections (such as sets) explicitly before Pydantic
        # validation, which would otherwise coerce a set into an arbitrarily ordered list.
        if not isinstance(cls.hooks, list):
            raise InvalidExtensionConfigurationParameterTypeError(
                extension_str=getattr(cls, "name", None)
                or resolve_extension_filepath(cls),
                parameter_name="hooks",
                parameter_type=str(list[type[BaseAgentHook]]),
            )
        cls.root_directory = pathlib.Path(
            resolve_extension_filepath(cls),
        ).parents[0]

        cls._validate_metadata()
        assert cls.name is not None

        if cls.agent_type == "":
            raise EmptyAgentTypeNameError(agent_handler_str=cls.name)

        # Remap the capabilities to a dictionary for easier access by name. References are
        # kept apart: the handlers they name are only known when this one is loaded.
        dependency_labels = {
            dependency.name for dependency in cls.extension_dependencies
        }
        capabilities = {}
        capability_references = set()
        for capability in cls.capabilities:
            if isinstance(capability, CapabilityReference):
                if capability.handler_label not in dependency_labels:
                    raise UndeclaredCapabilityReferenceDependencyError(
                        agent_handler_str=cls.name,
                        referenced_handler_label=capability.handler_label,
                    )
                capability_references.add(capability)
                continue
            if capability.name in capabilities:
                raise DuplicateAgentCapabilityNameError(
                    agent_handler_str=cls.name,
                    agent_capability_name=capability.name,
                )
            capabilities[capability.name] = capability
        cls.capabilities = capabilities
        cls.capability_references = frozenset(capability_references)

        seen_hook_names: set[str] = set()
        for hook in cls.hooks:
            if hook.name in seen_hook_names:
                raise DuplicateAgentHookNameError(
                    agent_handler_str=cls.name,
                    agent_hook_name=hook.name,
                )
            seen_hook_names.add(hook.name)
        cls.hooks = tuple(cls.hooks)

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
            f"capabilities={self.capabilities!r}, "
            f"hooks={self.hooks!r}"
            f")"
        )
