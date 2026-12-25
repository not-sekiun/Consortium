import uuid
from typing import Any, BinaryIO

from loguru import logger
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from consortium.api.models.enums import State
from consortium.framework._core.extensions import is_valid_extension_label
from consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions import (
    InvalidRemoteAgentTemplateError,
    RemoteAgentTemplateNotFoundError,
    RemoteBuildNotFoundError,
    RemoteProviderNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.payload_objects import Payload
from consortium.server.objects.remote_provider_objects import RemoteProviderSession
from consortium.server.remote.remote_agent_template import (
    RemoteAgentTemplate,
    RemoteAgentTemplateRegistration,
)
from consortium.server.remote.remote_build import RemoteBuild
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import normalize_uuid


# Knows nothing of gRPC, which is an optional dependency: the gRPC server calls it.
class RemoteProvidersService:
    def __init__(
        self,
        release_service: ReleaseService,
        agent_handlers_service: AgentHandlersService,
        agent_templates_service: AgentTemplatesService,
        payloads_service: PayloadsService,
    ):
        self._release_service = release_service
        self._agent_handlers_service = agent_handlers_service
        self._agent_templates_service = agent_templates_service
        self._payloads_service = payloads_service
        self._sessions: dict[str, RemoteProviderSession] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Remote Providers Service"

    def __repr__(self) -> str:
        return "RemoteProvidersService()"

    @log_and_propagate_error_on_service_method
    def get_all_remote_provider_sessions(self) -> list[RemoteProviderSession]:
        return list(self._sessions.values())

    @log_and_propagate_error_on_service_method
    def get_remote_provider_session_by_session_id(
        self, session_id: str | uuid.UUID
    ) -> RemoteProviderSession:
        session_id = normalize_uuid(value=session_id)
        try:
            return self._sessions[session_id]
        except KeyError:
            raise RemoteProviderNotFoundError(session_id=session_id) from None

    @log_and_propagate_error_on_service_method
    def add_remote_provider_session(self, session: RemoteProviderSession) -> None:
        self._sessions[str(session.session_id)] = session
        self._logger.info(
            "Remote provider {} connected from {}", session, session.remote_address
        )

    # Its generators stay. They can start again once a provider registers their template.
    @log_and_propagate_error_on_service_method
    def remove_remote_provider_session(self, session: RemoteProviderSession) -> None:
        del self._sessions[str(session.session_id)]
        for agent_template in session.agent_templates.values():
            self._agent_templates_service.remove_remote_agent_template_by_agent_template_id(
                agent_template_id=agent_template.agent_template_id
            )
        for build in session.builds.values():
            build.finish(
                state=State.ERRORED,
                error_message="The remote provider disconnected.",
            )
        self._logger.info("Remote provider {} disconnected", session)

    @log_and_propagate_error_on_service_method
    def add_remote_agent_template(
        self,
        session: RemoteProviderSession,
        registration: RemoteAgentTemplateRegistration,
    ) -> RemoteAgentTemplate:
        self._validate_registration(registration=registration)
        # Raises if no handler of this type is loaded.
        self._agent_handlers_service.get_agent_handler_by_agent_type(
            agent_type=registration.agent_type
        )
        agent_template = RemoteAgentTemplate(
            session=session,
            agent_templates_service=self._agent_templates_service,
            payloads_service=self._payloads_service,
            registration=registration,
        )
        self._agent_templates_service.add_remote_agent_template(
            agent_template=agent_template
        )
        session.agent_templates[agent_template.label] = agent_template
        self._logger.info(
            "Remote provider {} registered agent template {}", session, agent_template
        )
        return agent_template

    # Builds that are running go on.
    @log_and_propagate_error_on_service_method
    def remove_remote_agent_template(
        self, session: RemoteProviderSession, label: str
    ) -> None:
        if label not in session.agent_templates:
            raise RemoteAgentTemplateNotFoundError(label=label)
        agent_template = session.agent_templates.pop(label)
        self._agent_templates_service.remove_remote_agent_template_by_agent_template_id(
            agent_template_id=agent_template.agent_template_id
        )
        self._logger.info(
            "Remote provider {} unregistered agent template {}", session, agent_template
        )

    # Only the provider that runs a build knows all three IDs.
    @log_and_propagate_error_on_service_method
    def get_remote_build(
        self, session_id: str, build_id: str, payload_id: str
    ) -> RemoteBuild:
        for session in self._sessions.values():
            build = session.builds.get(build_id)
            if (
                str(session.session_id) == session_id
                and build is not None
                and not build.finished.done()
                and str(build.payload_id) == payload_id
            ):
                return build
        raise RemoteBuildNotFoundError(build_id=build_id)

    # `content` is an archive of a directory if there is an `archive_format`.
    @log_and_propagate_error_on_service_method
    async def create_payload(
        self,
        build: RemoteBuild,
        content: BinaryIO,
        archive_format: str | None,
        name: str | None,
        description: str,
        payload_data: dict[str, Any],
    ) -> Payload:
        if archive_format is None:
            payload = await self._payloads_service.create_payload_file(
                agent_template_id=build.agent_template.agent_template_id,
                build_parameters=build.parameters,
                content=content,
                payload_data=payload_data,
                resource_id=build.payload_id,
                name=name,
                description=description,
            )
        else:
            payload = await self._payloads_service.create_payload_directory(
                agent_template_id=build.agent_template.agent_template_id,
                build_parameters=build.parameters,
                content=content,
                payload_data=payload_data,
                resource_id=build.payload_id,
                archive_file_format=archive_format,
                name=name,
                description=description,
            )
        build.event_logger.artifact(
            message=f"Uploaded payload '{payload.name}' ({build.payload_id})"
        )
        return payload

    # What the metadata of an extension class is checked for when it is defined or loaded.
    def _validate_registration(
        self, registration: RemoteAgentTemplateRegistration
    ) -> None:
        def refuse(reason: str) -> InvalidRemoteAgentTemplateError:
            return InvalidRemoteAgentTemplateError(
                label=registration.label, reason=reason
            )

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
        current_version = self._release_service.release.version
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
        for kind, names in (
            ("option", [option.name for option in registration.options]),
            ("build step", [name for name, _ in registration.build_steps]),
        ):
            if "" in names:
                raise refuse(f"It has a {kind} without a name.")
            if len(set(names)) != len(names):
                raise refuse(f"It has more than one {kind} with the same name.")
