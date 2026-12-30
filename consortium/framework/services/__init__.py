"""The services that an extension reaches the server through, as `self.services`.

These are protocols: the server implements them, so an extension can name them in type
hints without importing the server.
"""

from consortium.framework.services.agent_file_manager_service import (
    AgentFileManagerServiceProtocol,
)
from consortium.framework.services.agent_generators_service import (
    AgentGeneratorsServiceProtocol,
)
from consortium.framework.services.agent_handlers_service import (
    AgentHandlersServiceProtocol,
)
from consortium.framework.services.agent_templates_payloads_service import (
    AgentTemplatesPayloadsServiceProtocol,
)
from consortium.framework.services.agent_templates_service import (
    AgentTemplatesServiceProtocol,
)
from consortium.framework.services.agents_service import AgentsServiceProtocol
from consortium.framework.services.artifacts_service import ArtifactsServiceProtocol
from consortium.framework.services.assets_service import AssetsServiceProtocol
from consortium.framework.services.authorization_service import (
    AuthorizationServiceProtocol,
)
from consortium.framework.services.channels_service import ChannelsServiceProtocol
from consortium.framework.services.connected_agents_service import (
    ConnectedAgentsServiceProtocol,
)
from consortium.framework.services.credentials_service import (
    CredentialsServiceProtocol,
)
from consortium.framework.services.encryption_service import (
    EncryptionServiceProtocol,
)
from consortium.framework.services.event_hooks_service import EventHooksServiceProtocol
from consortium.framework.services.events_service import EventsServiceProtocol
from consortium.framework.services.extension_app_service import (
    ExtensionAppServiceProtocol,
    ExtensionHttpAuthProtocol,
)
from consortium.framework.services.extension_database_service import (
    ExtensionDatabaseServiceProtocol,
)
from consortium.framework.services.extension_services import (
    AgentCapabilityServicesProtocol,
    AgentGeneratorServicesProtocol,
    ExtensionServicesProtocol,
    ListenerServicesProtocol,
)
from consortium.framework.services.listener_templates_service import (
    ListenerTemplatesServiceProtocol,
)
from consortium.framework.services.listeners_service import ListenersServiceProtocol
from consortium.framework.services.logging_service import (
    LoggingServiceProtocol,
    SinkInfo,
)
from consortium.framework.services.paths_service import PathsServiceProtocol
from consortium.framework.services.payloads_service import PayloadsServiceProtocol
from consortium.framework.services.plugins_service import PluginsServiceProtocol
from consortium.framework.services.release_service import ReleaseServiceProtocol
from consortium.framework.services.server_config_service import (
    ServerConfigServiceProtocol,
)
from consortium.framework.services.staging_service import StagingServiceProtocol
from consortium.framework.services.tasks_service import TasksServiceProtocol
from consortium.framework.services.user_accounts_service import (
    UserAccountsServiceProtocol,
)
from consortium.framework.services.users_service import UsersServiceProtocol

__all__ = [
    "AgentCapabilityServicesProtocol",
    "AgentFileManagerServiceProtocol",
    "AgentGeneratorServicesProtocol",
    "AgentGeneratorsServiceProtocol",
    "AgentHandlersServiceProtocol",
    "AgentTemplatesPayloadsServiceProtocol",
    "AgentTemplatesServiceProtocol",
    "AgentsServiceProtocol",
    "ArtifactsServiceProtocol",
    "AssetsServiceProtocol",
    "AuthorizationServiceProtocol",
    "ChannelsServiceProtocol",
    "ConnectedAgentsServiceProtocol",
    "CredentialsServiceProtocol",
    "EncryptionServiceProtocol",
    "EventHooksServiceProtocol",
    "EventsServiceProtocol",
    "ExtensionAppServiceProtocol",
    "ExtensionDatabaseServiceProtocol",
    "ExtensionHttpAuthProtocol",
    "ExtensionServicesProtocol",
    "ListenerServicesProtocol",
    "ListenerTemplatesServiceProtocol",
    "ListenersServiceProtocol",
    "LoggingServiceProtocol",
    "PathsServiceProtocol",
    "PayloadsServiceProtocol",
    "PluginsServiceProtocol",
    "ReleaseServiceProtocol",
    "ServerConfigServiceProtocol",
    "SinkInfo",
    "StagingServiceProtocol",
    "TasksServiceProtocol",
    "UserAccountsServiceProtocol",
    "UsersServiceProtocol",
]
