# Maps the server's internal records to the wire models its routes return. Every field
# that crosses the wire is named here explicitly, so what a response exposes is a
# decision made in one place rather than inherited from an internal type.
from consortium.api.models.agent_template_models import (
    AgentTemplateReferenceModel,
)
from consortium.api.models.credential_models import CredentialSecretModel
from consortium.api.models.listener_template_models import (
    ListenerTemplateReferenceModel,
)
from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.api.models.role_models import RoleModel, RoleReferenceModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.framework.objects.credential_objects import CredentialSecret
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


def credential_secret_to_model(secret: CredentialSecret) -> CredentialSecretModel:
    return CredentialSecretModel(
        credential_id=secret.credential_id,
        realm=secret.realm,
        username=secret.username,
        secret_type=secret.secret_type,
        secret=secret.secret,
        secret_hash=secret.secret_hash,
        secret_length=secret.secret_length,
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
            AgentTemplateReferenceModel(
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
