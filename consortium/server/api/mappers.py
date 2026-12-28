# Maps the server's internal records to the wire models its routes return. Every field
# that crosses the wire is named here explicitly, so what a response exposes is a
# decision made in one place rather than inherited from an internal type.
from consortium.api.models.agent_template_models import (
    LiveAgentTemplateReferenceModel,
)
from consortium.api.models.credential_models import (
    CredentialAgentReferenceModel,
    CredentialModel,
    CredentialSecretModel,
    CredentialSightingModel,
)
from consortium.api.models.listener_template_models import (
    ListenerTemplateReferenceModel,
)
from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.api.models.role_models import RoleModel, RoleReferenceModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.framework.objects.credential_objects import (
    Credential,
    CredentialAgentReference,
    CredentialSecret,
    CredentialSighting,
)
from consortium.framework.objects.role_objects import Role, RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.server.objects.remote_provider_objects import RemoteProvider


def role_reference_to_model(role: RoleReference) -> RoleReferenceModel:
    return RoleReferenceModel(
        role_id=role.role_id, name=role.name, description=role.description
    )


def role_to_model(role: Role) -> RoleModel:
    return RoleModel(
        role_id=role.role_id,
        name=role.name,
        description=role.description,
        permissions=list(role.permissions),
    )


def user_account_to_model(user_account: UserAccount) -> UserAccountModel:
    return UserAccountModel(
        user_account_id=user_account.user_account_id,
        username=user_account.username,
        role=role_reference_to_model(role=user_account.role),
    )


def credential_to_model(credential: Credential) -> CredentialModel:
    return CredentialModel(
        credential_id=credential.credential_id,
        realm=credential.realm,
        username=credential.username,
        secret_type=credential.secret_type,
        secret_hash=credential.secret_hash,
        secret_length=credential.secret_length,
        status=credential.status,
        description=credential.description,
        tags=list(credential.tags),
        credential_data=dict(credential.credential_data),
        sighting_count=credential.sighting_count,
        datetime_first_seen=credential.datetime_first_seen,
        datetime_last_seen=credential.datetime_last_seen,
        datetime_updated=credential.datetime_updated,
    )


def credential_secret_to_model(secret: CredentialSecret) -> CredentialSecretModel:
    return CredentialSecretModel(
        credential_id=secret.credential_id,
        realm=secret.realm,
        username=secret.username,
        secret_type=secret.secret_type,
        secret=secret.secret,
    )


def credential_agent_reference_to_model(
    agent: CredentialAgentReference,
) -> CredentialAgentReferenceModel:
    return CredentialAgentReferenceModel(
        agent_id=agent.agent_id,
        name=agent.name,
        agent_type=agent.agent_type,
    )


def credential_sighting_to_model(
    sighting: CredentialSighting,
) -> CredentialSightingModel:
    return CredentialSightingModel(
        sighting_id=sighting.sighting_id,
        credential_id=sighting.credential_id,
        agent=(
            credential_agent_reference_to_model(agent=sighting.agent)
            if sighting.agent is not None
            else None
        ),
        task_id=sighting.task_id,
        artifact_id=sighting.artifact_id,
        host=sighting.host,
        origin=sighting.origin,
        datetime_first_seen=sighting.datetime_first_seen,
        datetime_last_seen=sighting.datetime_last_seen,
    )


def remote_provider_to_summary_model(
    remote_provider: RemoteProvider,
) -> RemoteProviderSummaryModel:
    return RemoteProviderSummaryModel(
        provider_id=remote_provider.provider_id,
        provider_name=remote_provider.provider_name,
        remote_address=remote_provider.remote_address,
        datetime_last_seen=remote_provider.datetime_last_seen,
    )


def remote_provider_to_model(
    remote_provider: RemoteProvider,
) -> RemoteProviderModel:
    return RemoteProviderModel(
        provider_id=remote_provider.provider_id,
        provider_name=remote_provider.provider_name,
        protocol_version=remote_provider.protocol_version,
        remote_address=remote_provider.remote_address,
        datetime_connected=remote_provider.datetime_connected,
        datetime_last_seen=remote_provider.datetime_last_seen,
        registered_agent_templates=[
            LiveAgentTemplateReferenceModel(
                agent_template_id=agent_template.agent_template_id,
                label=agent_template.label,
                name=agent_template.name,
            )
            for agent_template in remote_provider.agent_templates.values()
        ],
        registered_listener_templates=[
            ListenerTemplateReferenceModel(
                listener_template_id=listener_template.listener_template_id,
                label=listener_template.label,
                name=listener_template.name,
            )
            for listener_template in remote_provider.listener_templates.values()
        ],
    )
