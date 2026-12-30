import datetime
import pathlib
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any

from consortium.server.database.credentials_database import CredentialsDatabase
from consortium.server.database.encryption_database import EncryptionDatabase
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.database.roles_database import RolesDatabase
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.database.tasks_database import TasksDatabase
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.repository_models import (
    PersistentArtifactDataModel,
    PersistentAssetDataModel,
    PersistentPayloadDataModel,
    RepositoryName,
)
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.agent_file_manager_service import (
    AgentFileManagerService,
)
from consortium.server.services.agent_generators_service import AgentGeneratorsService
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.agent_templates_payloads_service import (
    AgentTemplatesPayloadsService,
)
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.app_service import AppService
from consortium.server.services.artifacts_service import ArtifactsService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.channels_websocket_service import (
    ChannelsWebsocketService,
)
from consortium.server.services.connected_agents_service import ConnectedAgentsService
from consortium.server.services.credentials_service import CredentialsService
from consortium.server.services.database_service import DatabaseService
from consortium.server.services.encryption_service import EncryptionService
from consortium.server.services.event_hooks_service import EventHooksService
from consortium.server.services.events_service import EventsService
from consortium.server.services.events_websocket_service import EventsWebsocketService
from consortium.server.services.extension_app_service import ExtensionAppService
from consortium.server.services.extension_database_service import (
    ExtensionDatabaseService,
)
from consortium.server.services.extension_store_service import ExtensionStoreService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.agent_template_kind import (
    AgentTemplateKind,
)
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.extensions.kinds.listener_template_kind import (
    ListenerTemplateKind,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.paths_service import PathsService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.plugins_service import PluginsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.services.remote_providers_service import RemoteProvidersService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.services.staging_service import StagingService
from consortium.server.services.task_execution_service import TaskExecutionService
from consortium.server.services.tasks_service import TasksService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.services.users_service import UsersService
from consortium.server.services.websocket_tickets_service import (
    WebsocketTicketsService,
)

if TYPE_CHECKING:
    from consortium.framework.agents.base_agent_template import BaseAgentTemplate
    from consortium.framework.listeners.base_listener import BaseListener
    from consortium.framework.objects.agent_objects import AgentProtocol


# These four implement the protocols in `consortium.framework.services.extension_services`,
# which are the types that extensions see.
@dataclass(frozen=True)
class ExtensionServices:
    server_config: ServerConfigService
    logging: LoggingService
    authorization: AuthorizationService
    paths: PathsService
    release: ReleaseService
    events: EventsService
    event_hooks: EventHooksService
    agent_handlers: AgentHandlersService
    agent_templates: AgentTemplatesService
    agent_generators: AgentGeneratorsService
    listener_templates: ListenerTemplatesService
    listeners: ListenersService
    tasks: TasksService
    channels: ChannelsService
    agents: AgentsService
    payloads: PayloadsService
    staging: StagingService
    assets: AssetsService
    artifacts: ArtifactsService
    credentials: CredentialsService
    user_accounts: UserAccountsService
    users: UsersService
    plugins: PluginsService
    encryption: EncryptionService
    # These two are scoped to the extension these services were bound to, by its label,
    # and shared by every object created from the extension.
    extension_app: ExtensionAppService
    extension_database: ExtensionDatabaseService

    def _for_agent_generator(
        self, agent_template: BaseAgentTemplate
    ) -> AgentGeneratorServices:
        return AgentGeneratorServices(
            **_extension_services_fields(services=self),
            agent_templates_payloads=AgentTemplatesPayloadsService(
                agent_template_id=agent_template.agent_template_id,
                payloads_service=self.payloads,
            ),
        )

    def _for_agent_capability(self, agent: AgentProtocol) -> AgentCapabilityServices:
        return AgentCapabilityServices(
            **_extension_services_fields(services=self),
            agent_file_manager=AgentFileManagerService(
                agent=agent,
                assets_service=self.assets,
                artifacts_service=self.artifacts,
            ),
        )

    def _for_listener(self, listener: BaseListener) -> ListenerServices:
        return ListenerServices(
            **_extension_services_fields(services=self),
            connected_agents=ConnectedAgentsService(
                listener=listener, agents_service=self.agents
            ),
        )


# The fields every extension object gets, copied into the services of one object kind.
def _extension_services_fields(services: ExtensionServices) -> dict[str, Any]:
    return {
        field.name: getattr(services, field.name) for field in fields(ExtensionServices)
    }


@dataclass(frozen=True)
class AgentGeneratorServices(ExtensionServices):
    agent_templates_payloads: AgentTemplatesPayloadsService


@dataclass(frozen=True)
class AgentCapabilityServices(ExtensionServices):
    agent_file_manager: AgentFileManagerService


@dataclass(frozen=True)
class ListenerServices(ExtensionServices):
    connected_agents: ConnectedAgentsService


@dataclass(frozen=True)
class ServerServices:
    app: AppService
    server_config: ServerConfigService
    database: DatabaseService
    extension_store: ExtensionStoreService
    logging: LoggingService
    paths: PathsService
    authorization: AuthorizationService
    release: ReleaseService
    events: EventsService
    users: UsersService
    user_accounts: UserAccountsService
    events_websocket: EventsWebsocketService
    channels_websocket: ChannelsWebsocketService
    websocket_tickets: WebsocketTicketsService
    event_hooks: EventHooksService
    agent_handlers: AgentHandlersService
    agent_templates: AgentTemplatesService
    agent_generators: AgentGeneratorsService
    listener_templates: ListenerTemplatesService
    listeners: ListenersService
    tasks: TasksService
    task_execution: TaskExecutionService
    channels: ChannelsService
    payloads: PayloadsService
    staging: StagingService
    agents: AgentsService
    assets: AssetsService
    artifacts: ArtifactsService
    credentials: CredentialsService
    payloads_repository: RepositoryService
    assets_repository: RepositoryService
    artifacts_repository: RepositoryService
    plugins: PluginsService
    encryption: EncryptionService
    # Only here, not in `ExtensionServices`: the gRPC server is what calls it.
    remote_providers: RemoteProvidersService
    # Only here, not in `ExtensionServices`: an extension must not load or unload others.
    extensions: ExtensionsService
    # The kinds `extensions` was built with, for its calls that take the kind of
    # what they load (`extensions.load` of an already-instantiated extension).
    plugin_kind: PluginKind
    event_hook_kind: EventHookKind
    agent_handler_kind: AgentHandlerKind
    agent_template_kind: AgentTemplateKind
    listener_template_kind: ListenerTemplateKind

    def to_extension_services(self, extension_label: str) -> ExtensionServices:
        return ExtensionServices(
            server_config=self.server_config,
            logging=self.logging,
            authorization=self.authorization,
            paths=self.paths,
            release=self.release,
            events=self.events,
            event_hooks=self.event_hooks,
            agent_handlers=self.agent_handlers,
            agent_templates=self.agent_templates,
            agent_generators=self.agent_generators,
            listener_templates=self.listener_templates,
            listeners=self.listeners,
            tasks=self.tasks,
            channels=self.channels,
            agents=self.agents,
            payloads=self.payloads,
            staging=self.staging,
            assets=self.assets,
            artifacts=self.artifacts,
            credentials=self.credentials,
            user_accounts=self.user_accounts,
            users=self.users,
            plugins=self.plugins,
            encryption=self.encryption,
            extension_app=ExtensionAppService(
                extension_label=extension_label,
                app_service=self.app,
                users_service=self.users,
                authorization_service=self.authorization,
            ),
            extension_database=self.extension_store.for_extension(
                extension_label=extension_label
            ),
        )


def build_server_services(
    server_config: ServerConfigModel,
    logging_config: LoggingConfigModel,
    log_color: bool,
    # Injectable server data directory allows for tests to spin up temporary directories
    # without mutating anything in the actual development environment.
    server_data_directory: pathlib.Path | None = None,
    server_config_yaml_file: pathlib.Path | None = None,
) -> ServerServices:
    """Builds every server service from the server and logging configuration.

    The database is not opened here; `Server` starts and stops the database service as
    part of its startup and shutdown procedures.

    Args:
        server_config: The server configuration.
        logging_config: The logging configuration the logging service is set up with.
        log_color: Whether the logs on the terminal are colored.
        server_data_directory: Overrides the directory the server reads and writes its
            data files from. Defaults to the project's `data/server` directory.
        server_config_yaml_file: The file `server_config` was loaded from. Defaults to
            `server_config.yaml` in the server data directory.

    Raises:
        LoggingServiceError: If the logging configuration cannot be applied.
        ConsortiumFileSystemError: If a framework file or directory is missing or
            invalid.
    """
    server_services: ServerServices | None = None

    def get_extension_services(extension_label: str) -> ExtensionServices:
        if server_services is None:
            raise RuntimeError(
                "Extension services accessed before build_server_services() finished."
            )
        return server_services.to_extension_services(extension_label=extension_label)

    # Logging service must be instantiated and configure default logging first before
    # any other service is initialized otherwise their debug logs that log on
    # constructor initialization will be incorrectly formatted
    logging_service = LoggingService()
    logging_service.configure_defaults(logging_config=logging_config, color=log_color)
    server_config_service = ServerConfigService(server_config=server_config)
    paths_service = PathsService(
        server_data_directory=server_data_directory,
        server_config_yaml_file=server_config_yaml_file,
    )
    # Must run before anything reads a path off `paths_service`, so a missing or
    # invalid framework file aborts startup with a clear typed error naming the file.
    paths_service.run_preflight_validations()
    # The values are hidden in the errors themselves, so that no log can show them.
    database_service = DatabaseService(
        server_config_service=server_config_service,
        show_query_values=logging_config.log_traceback_variables,
    )
    extension_store_service = ExtensionStoreService(database_service=database_service)
    user_accounts_database = UserAccountsDatabase(
        session_factory=database_service.session_factory,
    )
    release_service = ReleaseService(
        release_json_file=paths_service.release_json_file,
    )
    events_service = EventsService()
    users_service = UsersService(
        events_service=events_service,
        logging_service=logging_service,
        session_lifetime=datetime.timedelta(
            hours=server_config.sessions.lifetime_hours
        ),
    )
    authorization_service = AuthorizationService(
        users_service=users_service,
        roles_database=RolesDatabase(session_factory=database_service.session_factory),
    )
    user_accounts_service = UserAccountsService(
        users_service=users_service,
        logging_service=logging_service,
        user_accounts_database=user_accounts_database,
    )
    events_websocket_service = EventsWebsocketService(
        events_service=events_service,
        users_service=users_service,
        authorization_service=authorization_service,
    )
    websocket_tickets_service = WebsocketTicketsService()
    app_service = AppService()
    extension_timeouts = server_config.extensions.timeouts
    event_hook_kind = EventHookKind(
        events_service=events_service,
        extension_timeouts=extension_timeouts,
    )
    agent_handler_kind = AgentHandlerKind()
    listener_template_kind = ListenerTemplateKind()
    plugin_kind = PluginKind(extension_timeouts=extension_timeouts)
    # One registry holds every kind of extension, and the extensions service is the one
    # place that loads and unloads them. The per-kind services below are views over the
    # same registry. The order of the kinds is their priority: extensions that are
    # independent of each other load in it and shut down in the reverse of it. Event
    # hooks come before plugins so a hook is subscribed before a plugin emits events
    # from its setup, and are torn down after the plugins that emit them.
    extension_registry = ExtensionRegistry()
    agent_template_kind = AgentTemplateKind(
        extension_registry=extension_registry,
        agent_handler_kind=agent_handler_kind,
    )
    extensions_service = ExtensionsService(
        kinds=[
            listener_template_kind,
            agent_handler_kind,
            agent_template_kind,
            event_hook_kind,
            plugin_kind,
        ],
        registry=extension_registry,
        release_service=release_service,
        paths_service=paths_service,
        app_service=app_service,
        get_extension_services=get_extension_services,
        extensions_directory=paths_service.extensions_directory,
        extension_timeouts=extension_timeouts,
    )
    event_hooks_service = EventHooksService(
        extension_registry=extension_registry,
        event_hook_kind=event_hook_kind,
    )

    agent_handlers_service = AgentHandlersService(
        extension_registry=extension_registry,
        agent_handler_kind=agent_handler_kind,
    )
    agent_templates_service = AgentTemplatesService(
        extension_registry=extension_registry,
        agent_template_kind=agent_template_kind,
    )
    agent_generators_service = AgentGeneratorsService(
        agent_templates_service=agent_templates_service,
        events_service=events_service,
        extension_timeouts=extension_timeouts,
    )
    listener_templates_service = ListenerTemplatesService(
        extension_registry=extension_registry,
        listener_template_kind=listener_template_kind,
    )
    listeners_service = ListenersService(
        listener_templates_service=listener_templates_service,
        events_service=events_service,
        extension_timeouts=extension_timeouts,
    )

    channels_service = ChannelsService(events_service=events_service)
    channels_websocket_service = ChannelsWebsocketService(
        channels_service=channels_service,
        users_service=users_service,
        authorization_service=authorization_service,
    )
    tasks_database = TasksDatabase(session_factory=database_service.session_factory)
    tasks_service = TasksService(
        events_service=events_service,
        tasks_database=tasks_database,
        channels_service=channels_service,
    )
    task_execution_service = TaskExecutionService(
        events_service=events_service,
        tasks_service=tasks_service,
        channels_service=channels_service,
    )
    repository_database = RepositoryDatabase(
        session_factory=database_service.session_factory
    )
    payloads_repository_service = RepositoryService(
        repository_directory_path=paths_service.payloads_directory,
        repository_database=repository_database,
        repository_name=RepositoryName.PAYLOADS,
        data_model=PersistentPayloadDataModel,
    )
    payloads_service = PayloadsService(
        events_service=events_service,
        repository_service=payloads_repository_service,
        agent_templates_service=agent_templates_service,
    )
    remote_providers_service = RemoteProvidersService(
        release_service=release_service,
        agent_handlers_service=agent_handlers_service,
        agent_templates_service=agent_templates_service,
        listener_templates_service=listener_templates_service,
        payloads_service=payloads_service,
        get_extension_services=get_extension_services,
    )
    agents_service = AgentsService(
        events_service=events_service,
        task_execution_service=task_execution_service,
        listeners_service=listeners_service,
        payloads_service=payloads_service,
        agent_handlers_service=agent_handlers_service,
        extension_timeouts=extension_timeouts,
    )
    assets_repository_service = RepositoryService(
        repository_directory_path=paths_service.assets_directory,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
        data_model=PersistentAssetDataModel,
    )
    assets_service = AssetsService(
        events_service=events_service,
        repository_service=assets_repository_service,
        user_accounts_service=user_accounts_service,
    )
    stages_database = StagesDatabase(session_factory=database_service.session_factory)
    staging_service = StagingService(
        events_service=events_service,
        payloads_service=payloads_service,
        assets_service=assets_service,
        listeners_service=listeners_service,
        stages_database=stages_database,
    )
    artifacts_repository_service = RepositoryService(
        repository_directory_path=paths_service.artifacts_directory,
        repository_database=repository_database,
        repository_name=RepositoryName.ARTIFACTS,
        data_model=PersistentArtifactDataModel,
    )
    artifacts_service = ArtifactsService(
        events_service=events_service,
        repository_service=artifacts_repository_service,
        agents_service=agents_service,
    )
    credentials_database = CredentialsDatabase(
        session_factory=database_service.session_factory
    )
    credentials_service = CredentialsService(
        events_service=events_service,
        credentials_database=credentials_database,
        agents_service=agents_service,
    )
    plugins_service = PluginsService(
        extension_registry=extension_registry,
        plugin_kind=plugin_kind,
        extension_timeouts=extension_timeouts,
    )
    encryption_service = EncryptionService(
        events_service=events_service,
        encryption_database=EncryptionDatabase(
            session_factory=database_service.session_factory
        ),
    )

    server_services = ServerServices(
        app=app_service,
        server_config=server_config_service,
        database=database_service,
        extension_store=extension_store_service,
        logging=logging_service,
        paths=paths_service,
        authorization=authorization_service,
        release=release_service,
        events=events_service,
        users=users_service,
        user_accounts=user_accounts_service,
        events_websocket=events_websocket_service,
        channels_websocket=channels_websocket_service,
        websocket_tickets=websocket_tickets_service,
        event_hooks=event_hooks_service,
        agent_handlers=agent_handlers_service,
        agent_templates=agent_templates_service,
        agent_generators=agent_generators_service,
        listener_templates=listener_templates_service,
        listeners=listeners_service,
        tasks=tasks_service,
        task_execution=task_execution_service,
        channels=channels_service,
        payloads=payloads_service,
        staging=staging_service,
        agents=agents_service,
        assets=assets_service,
        artifacts=artifacts_service,
        credentials=credentials_service,
        payloads_repository=payloads_repository_service,
        assets_repository=assets_repository_service,
        artifacts_repository=artifacts_repository_service,
        plugins=plugins_service,
        encryption=encryption_service,
        remote_providers=remote_providers_service,
        extensions=extensions_service,
        plugin_kind=plugin_kind,
        event_hook_kind=event_hook_kind,
        agent_handler_kind=agent_handler_kind,
        agent_template_kind=agent_template_kind,
        listener_template_kind=listener_template_kind,
    )
    return server_services
