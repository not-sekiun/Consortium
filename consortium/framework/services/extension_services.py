from typing import TYPE_CHECKING, Protocol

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
)
from consortium.framework.services.extension_database_service import (
    ExtensionDatabaseServiceProtocol,
)
from consortium.framework.services.listener_templates_service import (
    ListenerTemplatesServiceProtocol,
)
from consortium.framework.services.listeners_service import ListenersServiceProtocol
from consortium.framework.services.logging_service import LoggingServiceProtocol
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

if TYPE_CHECKING:
    from consortium.framework.agents import BaseAgentTemplate
    from consortium.framework.listeners import BaseListener
    from consortium.framework.objects.agent_objects import AgentProtocol


# Structural only: the server implements these with frozen dataclasses, whose fields
# would take a property that they inherit as their default value.
class ExtensionServicesProtocol(Protocol):
    """The services that every extension gets from the server as `self.services`.

    `extension_app` and `extension_database` are scoped to the
    extension, by its label. All objects created from the extension share them.
    """

    @property
    def server_config(self) -> ServerConfigServiceProtocol: ...

    @property
    def logging(self) -> LoggingServiceProtocol: ...

    @property
    def authorization(self) -> AuthorizationServiceProtocol: ...

    @property
    def paths(self) -> PathsServiceProtocol: ...

    @property
    def release(self) -> ReleaseServiceProtocol: ...

    @property
    def events(self) -> EventsServiceProtocol: ...

    @property
    def event_hooks(self) -> EventHooksServiceProtocol: ...

    @property
    def agent_handlers(self) -> AgentHandlersServiceProtocol: ...

    @property
    def agent_templates(self) -> AgentTemplatesServiceProtocol: ...

    @property
    def agent_generators(self) -> AgentGeneratorsServiceProtocol: ...

    @property
    def listener_templates(self) -> ListenerTemplatesServiceProtocol: ...

    @property
    def listeners(self) -> ListenersServiceProtocol: ...

    @property
    def tasks(self) -> TasksServiceProtocol: ...

    @property
    def channels(self) -> ChannelsServiceProtocol: ...

    @property
    def agents(self) -> AgentsServiceProtocol: ...

    @property
    def payloads(self) -> PayloadsServiceProtocol: ...

    @property
    def staging(self) -> StagingServiceProtocol: ...

    @property
    def assets(self) -> AssetsServiceProtocol: ...

    @property
    def artifacts(self) -> ArtifactsServiceProtocol: ...

    @property
    def credentials(self) -> CredentialsServiceProtocol: ...

    @property
    def user_accounts(self) -> UserAccountsServiceProtocol: ...

    @property
    def users(self) -> UsersServiceProtocol: ...

    @property
    def plugins(self) -> PluginsServiceProtocol: ...

    @property
    def encryption(self) -> EncryptionServiceProtocol: ...

    @property
    def extension_app(self) -> ExtensionAppServiceProtocol: ...

    @property
    def extension_database(self) -> ExtensionDatabaseServiceProtocol: ...

    # The services of the objects that an extension creates. The framework creates those
    # objects, but only the server can build their services.
    def _for_agent_generator(
        self, agent_template: BaseAgentTemplate
    ) -> AgentGeneratorServicesProtocol: ...

    def _for_agent_capability(
        self, agent: AgentProtocol
    ) -> AgentCapabilityServicesProtocol: ...

    def _for_listener(self, listener: BaseListener) -> ListenerServicesProtocol: ...


class AgentGeneratorServicesProtocol(ExtensionServicesProtocol, Protocol):
    """The services of an agent generator and its build steps."""

    @property
    def agent_templates_payloads(
        self,
    ) -> AgentTemplatesPayloadsServiceProtocol: ...


class AgentCapabilityServicesProtocol(ExtensionServicesProtocol, Protocol):
    """The services of an agent capability."""

    @property
    def agent_file_manager(self) -> AgentFileManagerServiceProtocol: ...


class ListenerServicesProtocol(ExtensionServicesProtocol, Protocol):
    """The services of a listener."""

    @property
    def connected_agents(self) -> ConnectedAgentsServiceProtocol: ...
