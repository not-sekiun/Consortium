import pathlib
from dataclasses import dataclass

from consortium.server.database.roles_database import RolesDatabase
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.repository_models import (
    PersistentArtifactDataModel,
    PersistentAssetDataModel,
    PersistentPayloadDataModel,
)
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.agent_generators_service import AgentGeneratorsService
from consortium.server.services.agent_profiles_service import AgentProfilesService
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.app_service import AppService
from consortium.server.services.artifacts_service import ArtifactsService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.c2_types_service import C2TypesService
from consortium.server.services.database_service import DatabaseService
from consortium.server.services.event_hooks_service import EventHooksService
from consortium.server.services.events_service import EventsService
from consortium.server.services.events_websocket_service import EventsWebsocketService
from consortium.server.services.extension_loader_services.agent_profile_loader_service import (
    AgentProfileLoaderService,
)
from consortium.server.services.extension_loader_services.event_hook_loader_service import (
    EventHookLoaderService,
)
from consortium.server.services.extension_loader_services.listener_profile_loader_service import (
    ListenerProfileLoaderService,
)
from consortium.server.services.extension_loader_services.plugin_loader_service import (
    PluginLoaderService,
)
from consortium.server.services.extension_registry_services.agent_profile_registry_service import (
    AgentProfileRegistryService,
)
from consortium.server.services.extension_registry_services.event_hook_registry_service import (
    EventHookRegistryService,
)
from consortium.server.services.extension_registry_services.listener_profile_registry_service import (
    ListenerProfileRegistryService,
)
from consortium.server.services.extension_registry_services.plugin_registry_service import (
    PluginRegistryService,
)
from consortium.server.services.listener_profiles_service import ListenerProfilesService
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.paths_service import PathsService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.plugin_store_service import PluginStoreService
from consortium.server.services.plugins_service import PluginsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.services.task_runtime_service import TaskRuntimeService
from consortium.server.services.tasks_service import TasksService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.services.users_service import UsersService
from consortium.server.services.websocket_tickets_service import (
    WebsocketTicketsService,
)


@dataclass(frozen=True)
class ExtensionServices:
    server_config_service: ServerConfigService
    logging_service: LoggingService | None
    authorization_service: AuthorizationService
    paths_service: PathsService
    release_service: ReleaseService
    events_service: EventsService
    event_hooks_service: EventHooksService
    agent_profiles_service: AgentProfilesService
    agent_templates_service: AgentTemplatesService
    agent_generators_service: AgentGeneratorsService
    listener_profiles_service: ListenerProfilesService
    listener_templates_service: ListenerTemplatesService
    listeners_service: ListenersService
    c2_types_service: C2TypesService
    tasks_service: TasksService
    agents_service: AgentsService
    payloads_service: PayloadsService
    assets_service: AssetsService
    artifacts_service: ArtifactsService
    user_accounts_service: UserAccountsService
    users_service: UsersService
    plugins_service: PluginsService


@dataclass(frozen=True)
class ServerServices:
    app_service: AppService
    server_config_service: ServerConfigService
    database_service: DatabaseService
    plugin_store_service: PluginStoreService
    logging_service: LoggingService
    paths_service: PathsService
    authorization_service: AuthorizationService
    release_service: ReleaseService
    events_service: EventsService
    users_service: UsersService
    user_accounts_service: UserAccountsService
    events_websocket_service: EventsWebsocketService
    websocket_tickets_service: WebsocketTicketsService
    event_hooks_service: EventHooksService
    agent_profiles_service: AgentProfilesService
    agent_templates_service: AgentTemplatesService
    agent_generators_service: AgentGeneratorsService
    listener_profiles_service: ListenerProfilesService
    listener_templates_service: ListenerTemplatesService
    listeners_service: ListenersService
    c2_types_service: C2TypesService
    task_runtime_service: TaskRuntimeService
    tasks_service: TasksService
    payloads_service: PayloadsService
    agents_service: AgentsService
    assets_service: AssetsService
    artifacts_service: ArtifactsService
    payloads_repository_service: RepositoryService
    assets_repository_service: RepositoryService
    artifacts_repository_service: RepositoryService
    plugins_service: PluginsService

    def to_extension_services(self) -> ExtensionServices:
        return ExtensionServices(
            server_config_service=self.server_config_service,
            logging_service=self.logging_service,
            authorization_service=self.authorization_service,
            paths_service=self.paths_service,
            release_service=self.release_service,
            events_service=self.events_service,
            event_hooks_service=self.event_hooks_service,
            agent_profiles_service=self.agent_profiles_service,
            agent_templates_service=self.agent_templates_service,
            agent_generators_service=self.agent_generators_service,
            listener_profiles_service=self.listener_profiles_service,
            listener_templates_service=self.listener_templates_service,
            listeners_service=self.listeners_service,
            c2_types_service=self.c2_types_service,
            tasks_service=self.tasks_service,
            agents_service=self.agents_service,
            payloads_service=self.payloads_service,
            assets_service=self.assets_service,
            artifacts_service=self.artifacts_service,
            user_accounts_service=self.user_accounts_service,
            users_service=self.users_service,
            plugins_service=self.plugins_service,
        )


def build_server_services(
    server_config: ServerConfigModel,
    logging_config: LoggingConfigModel,
    # Injectable server data directory allows for tests to spin up temporary directories
    # without mutating anything in the actual development environment.
    server_data_directory: pathlib.Path | None = None,
) -> ServerServices:
    """Builds every server service from the server and logging configuration.

    The database is not opened here; `Server` starts and stops the database service as
    part of its startup and shutdown procedures.

    Args:
        server_config: The server configuration.
        logging_config: The logging configuration the logging service is set up with.
        server_data_directory: Overrides the directory the server reads and writes its
            data files from. Defaults to the project's `data/server` directory.

    Raises:
        LoggingServiceError: If the logging configuration cannot be applied.
        ConsortiumFileSystemError: If a framework file or directory is missing or
            invalid.
    """
    extension_services: ExtensionServices | None = None

    def get_extension_services() -> ExtensionServices:
        if extension_services is None:
            raise RuntimeError(
                "Extension services accessed before build_server_services() finished."
            )
        return extension_services

    # Logging service must be instantiated and configure default logging first before
    # any other service is initialized otherwise their debug logs that log on
    # constructor initialization will be incorrectly formatted
    logging_service = LoggingService()
    logging_service.configure_default_logging(logging_config=logging_config)
    server_config_service = ServerConfigService(server_config=server_config)
    paths_service = PathsService(server_data_directory=server_data_directory)
    # Must run before anything reads a path off `paths_service`, so a missing or
    # invalid framework file aborts startup with a clear typed error naming the file.
    paths_service._run_preflight_path_validations()
    database_service = DatabaseService(server_config_service=server_config_service)
    authorization_service = AuthorizationService(
        roles_database=RolesDatabase(session_factory=database_service.session_factory),
    )
    plugin_store_service = PluginStoreService(database_service=database_service)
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
    event_hook_loader_service = EventHookLoaderService(
        release_service=release_service,
        paths_service=paths_service,
        get_extension_services=get_extension_services,
    )
    event_hook_registry_service = EventHookRegistryService(
        extension_loader_service=event_hook_loader_service,
        extension_framework_directory=paths_service.event_hooks_directory,
        events_service=events_service,
    )
    event_hooks_service = EventHooksService(
        events_service=events_service,
        paths_service=paths_service,
        event_hook_registry_service=event_hook_registry_service,
    )

    agent_profile_loader_service = AgentProfileLoaderService(
        release_service=release_service,
        paths_service=paths_service,
        get_extension_services=get_extension_services,
    )
    agent_profile_registry_service = AgentProfileRegistryService(
        extension_loader_service=agent_profile_loader_service,
        extension_framework_directory=paths_service.agents_directory,
    )
    listener_profile_loader_service = ListenerProfileLoaderService(
        release_service=release_service,
        paths_service=paths_service,
        get_extension_services=get_extension_services,
    )
    listener_profile_registry_service = ListenerProfileRegistryService(
        extension_loader_service=listener_profile_loader_service,
        extension_framework_directory=paths_service.listeners_directory,
    )

    c2_types_service = C2TypesService(
        listener_profile_registry_service=listener_profile_registry_service,
        agent_profile_registry_service=agent_profile_registry_service,
    )
    agent_profiles_service = AgentProfilesService(
        paths_service=paths_service,
        agent_profile_registry_service=agent_profile_registry_service,
    )
    agent_templates_service = AgentTemplatesService(
        agent_profiles_service=agent_profiles_service,
    )
    agent_generators_service = AgentGeneratorsService(
        agent_templates_service=agent_templates_service,
        events_service=events_service,
    )
    listener_profiles_service = ListenerProfilesService(
        paths_service=paths_service,
        listener_profile_registry_service=listener_profile_registry_service,
    )
    listener_templates_service = ListenerTemplatesService(
        listener_profiles_service=listener_profiles_service,
    )
    listeners_service = ListenersService(
        listener_templates_service=listener_templates_service,
        events_service=events_service,
    )

    task_runtime_service = TaskRuntimeService()
    tasks_service = TasksService(
        events_service=events_service,
        task_runtime_service=task_runtime_service,
    )
    payloads_repository_service = RepositoryService(
        repository_directory_path=paths_service.payloads_directory,
        data_model=PersistentPayloadDataModel,
    )
    payloads_service = PayloadsService(
        events_service=events_service,
        repository_service=payloads_repository_service,
        agent_templates_service=agent_templates_service,
    )
    agents_service = AgentsService(
        events_service=events_service,
        tasks_service=tasks_service,
        task_runtime_service=task_runtime_service,
        listeners_service=listeners_service,
        payloads_service=payloads_service,
        c2_types_service=c2_types_service,
        get_extension_services=get_extension_services,
    )
    assets_repository_service = RepositoryService(
        repository_directory_path=paths_service.assets_directory,
        data_model=PersistentAssetDataModel,
    )
    assets_service = AssetsService(
        events_service=events_service,
        repository_service=assets_repository_service,
        user_accounts_service=user_accounts_service,
    )
    artifacts_repository_service = RepositoryService(
        repository_directory_path=paths_service.artifacts_directory,
        data_model=PersistentArtifactDataModel,
    )
    artifacts_service = ArtifactsService(
        events_service=events_service,
        repository_service=artifacts_repository_service,
        agents_service=agents_service,
    )
    app_service = AppService(server_config_service=server_config_service)
    plugin_loader_service = PluginLoaderService(
        app_service=app_service,
        plugin_store_service=plugin_store_service,
        release_service=release_service,
        paths_service=paths_service,
        get_extension_services=get_extension_services,
    )
    plugin_registry_service = PluginRegistryService(
        app_service=app_service,
        plugin_store_service=plugin_store_service,
        extension_loader_service=plugin_loader_service,
        extension_framework_directory=paths_service.plugins_directory,
    )
    plugins_service = PluginsService(
        app_service=app_service,
        plugin_store_service=plugin_store_service,
        paths_service=paths_service,
        plugin_registry_service=plugin_registry_service,
    )

    server_services = ServerServices(
        app_service=app_service,
        server_config_service=server_config_service,
        database_service=database_service,
        plugin_store_service=plugin_store_service,
        logging_service=logging_service,
        paths_service=paths_service,
        authorization_service=authorization_service,
        release_service=release_service,
        events_service=events_service,
        users_service=users_service,
        user_accounts_service=user_accounts_service,
        events_websocket_service=events_websocket_service,
        websocket_tickets_service=websocket_tickets_service,
        event_hooks_service=event_hooks_service,
        agent_profiles_service=agent_profiles_service,
        agent_templates_service=agent_templates_service,
        agent_generators_service=agent_generators_service,
        listener_profiles_service=listener_profiles_service,
        listener_templates_service=listener_templates_service,
        listeners_service=listeners_service,
        c2_types_service=c2_types_service,
        task_runtime_service=task_runtime_service,
        tasks_service=tasks_service,
        payloads_service=payloads_service,
        agents_service=agents_service,
        assets_service=assets_service,
        artifacts_service=artifacts_service,
        payloads_repository_service=payloads_repository_service,
        assets_repository_service=assets_repository_service,
        artifacts_repository_service=artifacts_repository_service,
        plugins_service=plugins_service,
    )
    extension_services = server_services.to_extension_services()
    return server_services
