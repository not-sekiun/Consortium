import uuid
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Any, BinaryIO

from loguru import logger
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from consortium.api.models.enums import State
from consortium.framework._core.extensions import is_valid_extension_label
from consortium.framework._core.logger_type import LoggerType
from consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions import (
    InvalidRemoteAgentTemplateError,
    InvalidRemoteListenerTemplateError,
    RemoteAgentGeneratorRunNotFoundError,
    RemoteAgentTemplateNotFoundError,
    RemoteListenerRunNotFoundError,
    RemoteProviderNotFoundError,
)
from consortium.server.objects.payload_objects import Payload
from consortium.server.objects.remote_provider_objects import RemoteProvider
from consortium.server.remote.remote_agent_generator_run import RemoteAgentGeneratorRun
from consortium.server.remote.remote_agent_template import (
    RemoteAgentTemplate,
    RemoteAgentTemplateRegistration,
)
from consortium.server.remote.remote_listener_run import RemoteListenerRun
from consortium.server.remote.remote_listener_template import (
    RemoteListenerTemplate,
    RemoteListenerTemplateRegistration,
)
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import normalize_uuid

if TYPE_CHECKING:
    from consortium.server.server_services import ExtensionServices


# Knows nothing of gRPC, which is an optional dependency: the gRPC server calls it.
class RemoteProvidersService:
    def __init__(
        self,
        release_service: ReleaseService,
        agent_handlers_service: AgentHandlersService,
        agent_templates_service: AgentTemplatesService,
        listener_templates_service: ListenerTemplatesService,
        payloads_service: PayloadsService,
        get_extension_services: Callable[[str], ExtensionServices],
    ):
        self._release_service = release_service
        self._agent_handlers_service = agent_handlers_service
        self._agent_templates_service = agent_templates_service
        self._listener_templates_service = listener_templates_service
        self._payloads_service = payloads_service
        # A remote listener has the services of a listener of an extension.
        self._get_extension_services = get_extension_services
        self._remote_providers: dict[str, RemoteProvider] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Remote Providers Service"

    def __repr__(self) -> str:
        return "RemoteProvidersService()"

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[RemoteProvider]:
        return filter_sort_and_page_items(
            items=self._remote_providers.values(),
            get_id=lambda provider: provider.provider_id,
            get_search_texts=lambda provider: (provider.provider_name,),
            sort_keys={},
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=None,
            limit=limit,
            offset=offset,
        )

    @log_and_propagate_error_on_service_method
    def get(self, provider_id: str | uuid.UUID) -> RemoteProvider:
        provider_id = normalize_uuid(value=provider_id)
        try:
            return self._remote_providers[provider_id]
        except KeyError:
            raise RemoteProviderNotFoundError(provider_id=provider_id) from None

    @log_and_propagate_error_on_service_method
    def add(self, remote_provider: RemoteProvider) -> None:
        self._remote_providers[str(remote_provider.provider_id)] = remote_provider
        self._logger.info(
            "Remote provider {} connected from {}",
            remote_provider,
            remote_provider.remote_address,
        )

    # Its generators and listeners stay. They can start again once a provider registers
    # their template.
    @log_and_propagate_error_on_service_method
    def remove(self, remote_provider: RemoteProvider) -> None:
        del self._remote_providers[str(remote_provider.provider_id)]
        for agent_template in remote_provider.agent_templates.values():
            self._agent_templates_service.remove_remote(
                agent_template_id=agent_template.agent_template_id
            )
        for run in remote_provider.agent_generator_runs.values():
            run.finish(
                state=State.ERRORED,
                error_message="The remote provider disconnected.",
            )
        for listener_template in remote_provider.listener_templates.values():
            self._listener_templates_service.remove_remote(
                listener_template_id=listener_template.listener_template_id
            )
        for run in remote_provider.listener_runs.values():
            run.finish(
                state=State.ERRORED,
                error_message="The remote provider disconnected.",
            )
        self._logger.info("Remote provider {} disconnected", remote_provider)

    @log_and_propagate_error_on_service_method
    def add_remote_agent_template(
        self,
        remote_provider: RemoteProvider,
        registration: RemoteAgentTemplateRegistration,
    ) -> RemoteAgentTemplate:
        self._validate_registration(
            registration=registration,
            error_type=InvalidRemoteAgentTemplateError,
            names={
                "option": [option.name for option in registration.options],
                "build step": [name for name, _ in registration.build_steps],
            },
        )
        # Raises if no handler of this type is loaded.
        self._agent_handlers_service.get_by_agent_type(
            agent_type=registration.agent_type
        )
        agent_template = RemoteAgentTemplate(
            remote_provider=remote_provider,
            agent_templates_service=self._agent_templates_service,
            payloads_service=self._payloads_service,
            registration=registration,
        )
        self._agent_templates_service.add_remote(agent_template=agent_template)
        remote_provider.agent_templates[agent_template.label] = agent_template
        self._logger.info(
            "Remote provider {} registered agent template {}",
            remote_provider,
            agent_template,
        )
        return agent_template

    # Generators that are running go on.
    @log_and_propagate_error_on_service_method
    def remove_remote_agent_template(
        self, remote_provider: RemoteProvider, label: str
    ) -> None:
        if label not in remote_provider.agent_templates:
            raise RemoteAgentTemplateNotFoundError(label=label)
        agent_template = remote_provider.agent_templates.pop(label)
        self._agent_templates_service.remove_remote(
            agent_template_id=agent_template.agent_template_id
        )
        self._logger.info(
            "Remote provider {} unregistered agent template {}",
            remote_provider,
            agent_template,
        )

    @log_and_propagate_error_on_service_method
    def add_remote_listener_template(
        self,
        remote_provider: RemoteProvider,
        registration: RemoteListenerTemplateRegistration,
    ) -> RemoteListenerTemplate:
        self._validate_registration(
            registration=registration,
            error_type=InvalidRemoteListenerTemplateError,
            names={"option": [option.name for option in registration.options]},
        )
        if not registration.listener_type:
            raise InvalidRemoteListenerTemplateError(
                label=registration.label, reason="It has no listener type."
            )
        listener_template = RemoteListenerTemplate(
            remote_provider=remote_provider,
            services=self._get_extension_services(registration.label),
            registration=registration,
        )
        self._listener_templates_service.add_remote(listener_template=listener_template)
        remote_provider.listener_templates[listener_template.label] = listener_template
        self._logger.info(
            "Remote provider {} registered listener template {}",
            remote_provider,
            listener_template,
        )
        return listener_template

    # Listeners that are running go on. One that the provider does not have is gone, as it
    # asked: its registration was refused, or it unregisters the template again.
    @log_and_propagate_error_on_service_method
    def remove_remote_listener_template(
        self, remote_provider: RemoteProvider, label: str
    ) -> None:
        listener_template = remote_provider.listener_templates.pop(label, None)
        if listener_template is None:
            return
        self._listener_templates_service.remove_remote(
            listener_template_id=listener_template.listener_template_id
        )
        self._logger.info(
            "Remote provider {} unregistered listener template {}",
            remote_provider,
            listener_template,
        )

    # Only the provider that runs a listener knows the ID of the run.
    @log_and_propagate_error_on_service_method
    def get_remote_listener_run(self, run_id: str) -> RemoteListenerRun:
        for remote_provider in self._remote_providers.values():
            run = remote_provider.listener_runs.get(run_id)
            if (
                run is not None
                and not run.finished.done()
                and run.listener.status.state in (State.RUNNING, State.STOPPING)
            ):
                return run
        raise RemoteListenerRunNotFoundError()

    # Only the provider that runs a generator knows the ID of the run.
    @log_and_propagate_error_on_service_method
    def get_remote_agent_generator_run(self, run_id: str) -> RemoteAgentGeneratorRun:
        for remote_provider in self._remote_providers.values():
            run = remote_provider.agent_generator_runs.get(run_id)
            if run is not None and not run.finished.done():
                return run
        raise RemoteAgentGeneratorRunNotFoundError()

    # `content` is an archive of a directory if there is an `archive_format`.
    @log_and_propagate_error_on_service_method
    async def create_payload(
        self,
        run: RemoteAgentGeneratorRun,
        content: BinaryIO,
        archive_format: str | None,
        name: str | None,
        description: str,
        payload_data: dict[str, Any],
    ) -> Payload:
        if archive_format is None:
            payload = await self._payloads_service.create_file(
                agent_template_id=run.agent_template.agent_template_id,
                build_parameters=run.parameters,
                content=content,
                payload_data=payload_data,
                resource_id=run.payload_id,
                name=name,
                description=description,
            )
        else:
            payload = await self._payloads_service.create_directory(
                agent_template_id=run.agent_template.agent_template_id,
                build_parameters=run.parameters,
                content=content,
                payload_data=payload_data,
                resource_id=run.payload_id,
                archive_file_format=archive_format,
                name=name,
                description=description,
            )
        await run.event_logger.artifact(
            message=f"Uploaded payload '{payload.name}' ({run.payload_id})"
        )
        return payload

    # What the metadata of an extension class is checked for when it is defined or loaded.
    # `names` has the names that must differ from each other, by what they are of.
    def _validate_registration(
        self,
        registration: (
            RemoteAgentTemplateRegistration | RemoteListenerTemplateRegistration
        ),
        error_type: type[
            InvalidRemoteAgentTemplateError | InvalidRemoteListenerTemplateError
        ],
        names: dict[str, list[str]],
    ) -> None:
        def refuse(reason: str) -> Exception:
            return error_type(label=registration.label, reason=reason)

        if not is_valid_extension_label(registration.label):
            raise refuse(
                "A label may contain only ASCII letters, digits, '.', '_' and '-', and "
                "must start and end with a letter or digit."
            )
        try:
            if registration.version:
                Version(registration.version)
        except InvalidVersion:
            raise refuse(
                f"'{registration.version}' is not a valid version (PEP 440)."
            ) from None
        required_version = registration.compatible_framework_version
        current_version = self._release_service.current.version
        try:
            is_compatible = not required_version or Version(
                current_version
            ) in SpecifierSet(required_version)
        except InvalidSpecifier:
            raise refuse(
                f"'{required_version}' is not a valid version specifier (PEP 440)."
            ) from None
        if not is_compatible:
            raise refuse(
                f"It requires a framework version of '{required_version}', and this "
                f"server has {current_version}."
            )
        for kind, names_of_kind in names.items():
            if "" in names_of_kind:
                raise refuse(f"It has a {kind} without a name.")
            if len(set(names_of_kind)) != len(names_of_kind):
                raise refuse(f"It has more than one {kind} with the same name.")
