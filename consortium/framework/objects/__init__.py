"""The objects that services return and accept.

Live objects are protocols that the server implements. Records are plain classes.
"""

from consortium.framework.objects.agent_generator_objects import AgentGeneratorProtocol
from consortium.framework.objects.agent_objects import AgentProtocol
from consortium.framework.objects.agent_template_objects import AgentTemplateProtocol
from consortium.framework.objects.credential_objects import (
    Credential,
    CredentialAgentReference,
    CredentialBulkCreateResult,
    CredentialCreateResult,
    CredentialInput,
    CredentialSecret,
    CredentialSighting,
)
from consortium.framework.objects.encryption_objects import (
    EncryptionKey,
    EncryptionKeySecret,
    EncryptionProfile,
    EncryptionTlsCertificateInfo,
)
from consortium.framework.objects.listener_template_objects import (
    ListenerTemplateProtocol,
)
from consortium.framework.objects.release_objects import ReleaseFileModel
from consortium.framework.objects.repository_objects import (
    ArtifactProtocol,
    AssetProtocol,
    PayloadProtocol,
    RepositoryResourceProtocol,
)
from consortium.framework.objects.role_objects import Role, RoleReference
from consortium.framework.objects.server_config_objects import (
    DatabaseConfigProtocol,
    ExtensionsConfigProtocol,
    ExtensionTimeoutsConfigProtocol,
    GrpcAuthConfigProtocol,
    GrpcConfigProtocol,
    GrpcSSLConfigProtocol,
    InMemoryAdminConfigProtocol,
    ServerConfigProtocol,
    SessionsConfigProtocol,
    SSLConfigProtocol,
)
from consortium.framework.objects.stage_objects import (
    StageDeliveryProtocol,
    StageProtocol,
)
from consortium.framework.objects.task_objects import Task, TaskErrorRecord
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.objects.user_objects import UserProtocol

__all__ = [
    "AgentGeneratorProtocol",
    "AgentProtocol",
    "AgentTemplateProtocol",
    "ArtifactProtocol",
    "AssetProtocol",
    "Credential",
    "CredentialAgentReference",
    "CredentialBulkCreateResult",
    "CredentialCreateResult",
    "CredentialInput",
    "CredentialSecret",
    "CredentialSighting",
    "DatabaseConfigProtocol",
    "EncryptionKey",
    "EncryptionKeySecret",
    "EncryptionProfile",
    "EncryptionTlsCertificateInfo",
    "ExtensionTimeoutsConfigProtocol",
    "ExtensionsConfigProtocol",
    "GrpcAuthConfigProtocol",
    "GrpcConfigProtocol",
    "GrpcSSLConfigProtocol",
    "InMemoryAdminConfigProtocol",
    "ListenerTemplateProtocol",
    "PayloadProtocol",
    "ReleaseFileModel",
    "RepositoryResourceProtocol",
    "Role",
    "RoleReference",
    "SSLConfigProtocol",
    "ServerConfigProtocol",
    "SessionsConfigProtocol",
    "StageDeliveryProtocol",
    "StageProtocol",
    "Task",
    "TaskErrorRecord",
    "UserAccount",
    "UserProtocol",
]
