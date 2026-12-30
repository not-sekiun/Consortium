# Named response models for endpoints whose error responses may be one of several error
# shapes. Passing a bare union (`A | B`) as a route's response `model` leaves the union
# anonymous, so OpenAPI client generators invent ugly names like
# `Response404GetAgentTasksByAgentIdAndTaskId`. Each model below wraps its union in a
# single named RootModel (via `_create_union_response_model`) so the generated schema
# component, and therefore the generated client model, has a stable, readable name.
#
# The representative exception instances constructed here exist only to resolve each
# member's cached pydantic model (and its example) through `to_pydantic_model()`. They
# mirror the placeholder instances the API modules use, and because `to_pydantic_model()`
# caches by exception class, the union members line up with the same components the rest
# of the schema references.
import functools
import operator

from pydantic import BaseModel, RootModel, create_model

from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH
from consortium.framework.framework_exceptions import (
    agent_generators_framework_exceptions,
    agent_templates_framework_exceptions,
    listener_templates_framework_exceptions,
    listeners_framework_exceptions,
)
from consortium.framework.object_exceptions import (
    agent_object_exceptions,
    repository_object_exceptions,
)
from consortium.framework.service_exceptions import (
    agent_generators_service_exceptions,
    agents_service_exceptions,
    authorization_service_exceptions,
    credentials_service_exceptions,
    listeners_service_exceptions,
    repository_service_exceptions,
    staging_service_exceptions,
    user_accounts_service_exceptions,
)
from consortium.server.exceptions.api_exceptions import (
    agent_generators_api_exceptions,
    agent_templates_api_exceptions,
    agents_api_exceptions,
    credentials_api_exceptions,
    listener_templates_api_exceptions,
    listeners_api_exceptions,
    repository_api_exceptions,
    roles_api_exceptions,
    stages_api_exceptions,
    user_accounts_api_exceptions,
)
from consortium.server.exceptions.api_exceptions.base_api_exception import BaseAPIError
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    InternalServerError,
    UnprocessableEntityError,
)
from consortium.server.exceptions.api_exceptions.pydantic_validation_api_exceptions import (
    InvalidUUIDError,
)


def _create_union_response_model(
    name: str,
    exceptions: tuple[BaseAPIError, ...],
) -> type[BaseModel]:
    # Build a single named model for an error response whose body may be one of several
    # error shapes. Passing a bare union (`A | B`) as a route's response `model` leaves
    # the union anonymous, so OpenAPI client generators invent ugly names like
    # `Response404GetAgentTasksByAgentIdAndTaskId`. Wrapping the union in a named
    # RootModel gives the schema a stable component name (`name`) that generators reuse
    # verbatim. Each name must be used only once: two distinct classes sharing a name would
    # make the OpenAPI schema mangle both names.

    # `to_pydantic_model()` returns the cached, named pydantic model for each API
    # exception, so the union is over already-named components.
    error_models = tuple(exception.to_pydantic_model() for exception in exceptions)
    union_type = functools.reduce(operator.or_, error_models)
    return create_model(name, __base__=RootModel[union_type])


# Shared request-validation members. A malformed UUID path parameter and a failed
# Pydantic body validation are the two ways almost every endpoint can reject a request.
_invalid_uuid_error = InvalidUUIDError(
    resource_name="resource", uuid_value="<uuid_value>"
)
_unprocessable_entity_error = UnprocessableEntityError(
    detail={
        "validation_errors": [{"loc": ["string", 0], "msg": "string", "type": "string"}]
    },
)

# Agents.
_agent_capability_option_value_validation_error = agents_api_exceptions.AgentCapabilityOptionValueValidationError.from_consortium_exception(
    consortium_exception=agent_object_exceptions.AgentCapabilityOptionValueValidationError(
        agent_str="<agent_str>",
        option_name="<option_str>",
        option_value="<option_value>",
        error_message="<error_message>",
    ),
)
_agent_capability_option_not_found_error = (
    agents_api_exceptions.AgentCapabilityOptionNotFoundError.from_consortium_exception(
        consortium_exception=agent_object_exceptions.AgentCapabilityOptionNotFoundError(
            agent_str="<agent_str>",
            option_name="<option_str>",
            command="<command>",
            agent_type_str="<agent_type_str>",
        ),
    )
)
_missing_required_agent_capability_option_error = agents_api_exceptions.MissingRequiredAgentCapabilityOptionError.from_consortium_exception(
    consortium_exception=agent_object_exceptions.MissingRequiredAgentCapabilityOptionError(
        agent_str="<agent_str>",
        option_name="<option_str>",
        agent_capability_name="<agent_capability_name>",
    ),
)
_agent_capability_not_found_error = (
    agents_api_exceptions.AgentCapabilityNotFoundError.from_consortium_exception(
        consortium_exception=agent_object_exceptions.AgentCapabilityNotFoundError(
            command="<command>",
            agent_str="<agent_str>",
            agent_type_str="<agent_type_str>",
        ),
    )
)
_agent_capability_not_supported_error = (
    agents_api_exceptions.AgentCapabilityNotSupportedError.from_consortium_exception(
        consortium_exception=agent_object_exceptions.AgentCapabilityNotSupportedError(
            command="<command>",
            agent_str="<agent_str>",
            agent_type_str="<agent_type_str>",
        ),
    )
)
_agent_capability_validating_function_error = agents_api_exceptions.AgentCapabilityValidatingFunctionError.from_consortium_exception(
    consortium_exception=agent_object_exceptions.AgentCapabilityValidatingFunctionError(
        agent_str="<agent_str>",
        command="<command>",
        error_message="<error_message>",
        detail={"<key>": "<value>"},
    ),
)

# Listeners.
_listener_already_running_error = (
    listeners_api_exceptions.ListenerAlreadyRunningError.from_consortium_exception(
        consortium_exception=listeners_framework_exceptions.ListenerAlreadyRunningError(
            runnable_str="<listener_string>",
        ),
    )
)
_listener_start_error = (
    listeners_api_exceptions.ListenerStartError.from_consortium_exception(
        consortium_exception=listeners_framework_exceptions.ListenerStartError(
            runnable_str="<listener_string>",
            error_message="<error_message>",
            detail={"<key>": "<value>"},
        ),
    )
)
_listener_not_running_error = (
    listeners_api_exceptions.ListenerNotRunningError.from_consortium_exception(
        consortium_exception=listeners_framework_exceptions.ListenerNotRunningError(
            runnable_str="<listener_string>",
        ),
    )
)
_listener_stop_error = (
    listeners_api_exceptions.ListenerStopError.from_consortium_exception(
        consortium_exception=listeners_framework_exceptions.ListenerStopError(
            runnable_str="<listener_string>",
            error_message="<error_message>",
            detail={"<key>": "<value>"},
        ),
    )
)
_invalid_listener_parameter_name_error = listeners_api_exceptions.InvalidListenerParameterNameError.from_consortium_exception(
    consortium_exception=listeners_service_exceptions.InvalidListenerParameterNameError(
        listener_str="<listener_str>",
        parameter_name="<parameter_name>",
    ),
)
_invalid_listener_parameter_value_error = listeners_api_exceptions.InvalidListenerParameterValueError.from_consortium_exception(
    consortium_exception=listeners_service_exceptions.InvalidListenerParameterValueError(
        listener_str="<listener_str>",
        parameter_name="<parameter_name>",
        parameter_value="<parameter_value>",
        error_message="<error_message>",
    ),
)

# Agent generators.
_agent_generator_already_running_error = agent_generators_api_exceptions.AgentGeneratorAlreadyRunningError.from_consortium_exception(
    consortium_exception=agent_generators_framework_exceptions.AgentGeneratorAlreadyRunningError(
        runnable_str="<agent_generator_str>",
    ),
)
_agent_generator_start_error = agent_generators_api_exceptions.AgentGeneratorStartError.from_consortium_exception(
    consortium_exception=agent_generators_framework_exceptions.AgentGeneratorStartError(
        runnable_str="<agent_generator_str>",
        error_message="<error_message>",
        detail={"<key>": "<value>"},
    ),
)
_agent_generator_not_running_error = agent_generators_api_exceptions.AgentGeneratorNotRunningError.from_consortium_exception(
    consortium_exception=agent_generators_framework_exceptions.AgentGeneratorNotRunningError(
        runnable_str="<agent_generator_str>",
    ),
)
_agent_generator_stop_error = agent_generators_api_exceptions.AgentGeneratorStopError.from_consortium_exception(
    consortium_exception=agent_generators_framework_exceptions.AgentGeneratorStopError(
        runnable_str="<agent_generator_str>",
        error_message="<error_message>",
        detail={"<key>": "<value>"},
    ),
)
_invalid_agent_generator_parameter_name_error = agent_generators_api_exceptions.InvalidAgentGeneratorParameterNameError.from_consortium_exception(
    consortium_exception=agent_generators_service_exceptions.InvalidAgentGeneratorParameterNameError(
        parameter_name="<parameter_name>",
        agent_generator_str="<agent_generator>",
    ),
)
_invalid_agent_generator_parameter_value_error = agent_generators_api_exceptions.InvalidAgentGeneratorParameterValueError.from_consortium_exception(
    consortium_exception=agent_generators_service_exceptions.InvalidAgentGeneratorParameterValueError(
        agent_generator_str="<agent_generator>",
        parameter_name="<parameter_name>",
        parameter_value="<parameter_value>",
        error_message="<error_message>",
    ),
)

# Agent templates.
_agent_template_option_value_error = agent_templates_api_exceptions.AgentTemplateOptionValueValidationError.from_consortium_exception(
    consortium_exception=agent_templates_framework_exceptions.AgentTemplateOptionValueValidationError(
        agent_template_str="<agent_template>",
        option_name="<option_str>",
        option_value="<option_value>",
        error_message="<error_message>",
    ),
)
_agent_template_option_not_found_error = agent_templates_api_exceptions.AgentTemplateOptionNotFoundError.from_consortium_exception(
    consortium_exception=agent_templates_framework_exceptions.AgentTemplateOptionNotFoundError(
        agent_template_str="<agent_template>",
        option_name="<option_str>",
    ),
)
_missing_required_agent_template_option_error = agent_templates_api_exceptions.MissingRequiredAgentTemplateOptionError.from_consortium_exception(
    consortium_exception=agent_templates_framework_exceptions.MissingRequiredAgentTemplateOptionError(
        agent_template_str="<agent_template>",
        option_name="<option_str>",
    ),
)
_agent_template_validating_function_error = agent_templates_api_exceptions.AgentTemplateValidatingFunctionError.from_consortium_exception(
    consortium_exception=agent_templates_framework_exceptions.AgentTemplateValidatingFunctionError(
        agent_template_str="<agent_template>",
        error_message="<error_message>",
        detail={"<key>": "<value>"},
    ),
)

# Listener templates.
_listener_template_option_value_validation_error = listener_templates_api_exceptions.ListenerTemplateOptionValueValidationError.from_consortium_exception(
    consortium_exception=listener_templates_framework_exceptions.ListenerTemplateOptionValueValidationError(
        listener_template_str="<listener_template_str>",
        option_name="<option_str>",
        option_value="<option_value>",
        error_message="<error_message>",
    ),
)
_listener_template_option_not_found_error = listener_templates_api_exceptions.ListenerTemplateOptionNotFoundError.from_consortium_exception(
    consortium_exception=listener_templates_framework_exceptions.ListenerTemplateOptionNotFoundError(
        listener_template_str="<listener_template>",
        option_name="<option_str>",
    ),
)
_missing_required_listener_template_option_error = listener_templates_api_exceptions.MissingRequiredListenerTemplateOptionError.from_consortium_exception(
    consortium_exception=listener_templates_framework_exceptions.MissingRequiredListenerTemplateOptionError(
        listener_template_str="<listener_template>",
        option_name="<option_str>",
    ),
)
_listener_template_validating_function_error = listener_templates_api_exceptions.ListenerTemplateValidatingFunctionError.from_consortium_exception(
    consortium_exception=listener_templates_framework_exceptions.ListenerTemplateValidatingFunctionError(
        listener_template_str="<listener_template>",
        error_message="<error_message>",
        detail={"<key>": "<value>"},
    ),
)

# User accounts. Creation and modification variants of each exception resolve to the same
# cached model, so the modification variants stand in for both here.
_user_account_username_already_exists_error = user_accounts_api_exceptions.UserAccountUsernameAlreadyExistsError.from_consortium_exception(
    consortium_exception=user_accounts_service_exceptions.UserAccountUsernameAlreadyExistsError._during_user_account_modification(
        username="<username>",
        user_account_str="<user_account>",
    ),
)
_invalid_user_account_username_error = user_accounts_api_exceptions.InvalidUserAccountUsernameError.from_consortium_exception(
    consortium_exception=user_accounts_service_exceptions.InvalidUserAccountUsernameError()._during_user_account_modification(
        user_account_str="<user_account>",
    ),
)
_empty_user_account_password_error = user_accounts_api_exceptions.EmptyUserAccountPasswordError.from_consortium_exception(
    consortium_exception=user_accounts_service_exceptions.EmptyUserAccountPasswordError()._during_user_account_modification(
        user_account_str="<user_account>",
    ),
)
_user_account_password_too_long_error = user_accounts_api_exceptions.UserAccountPasswordTooLongError.from_consortium_exception(
    consortium_exception=user_accounts_service_exceptions.UserAccountPasswordTooLongError._during_user_account_modification(
        user_account_str="<user_account>",
        max_length=MAX_PASSWORD_LENGTH,
    ),
)
_invalid_user_account_role_error = user_accounts_api_exceptions.InvalidUserAccountRoleError.from_consortium_exception(
    consortium_exception=user_accounts_service_exceptions.InvalidUserAccountRoleError._during_user_account_modification(
        user_account_str="<user_account>",
        role_id="<role_id>",
    ),
)

# Roles.
_empty_role_name_error = (
    roles_api_exceptions.EmptyRoleNameError.from_consortium_exception(
        consortium_exception=authorization_service_exceptions.EmptyRoleNameError(),
    )
)

# Stages.
_stage_not_found_error = (
    stages_api_exceptions.StageNotFoundError.from_consortium_exception(
        consortium_exception=staging_service_exceptions.StageNotFoundError(
            identifier="<stage_id>",
        ),
    )
)
_stage_resource_not_found_error = (
    repository_api_exceptions.RepositoryResourceNotFoundError.from_consortium_exception(
        consortium_exception=repository_service_exceptions.ResourceNotFoundError(
            resource_id="<resource_id>",
        ),
    )
)
_stage_listener_not_found_error = (
    listeners_api_exceptions.ListenerNotFoundError.from_consortium_exception(
        consortium_exception=listeners_service_exceptions.ListenerNotFoundError(
            listener_id="<listener_id>",
        ),
    )
)
_invalid_stage_key_error = (
    stages_api_exceptions.InvalidStageKeyError.from_consortium_exception(
        consortium_exception=staging_service_exceptions.InvalidStageKeyError(
            key="<key>",
            reason="<reason>",
        ),
    )
)
_invalid_stage_max_downloads_error = (
    stages_api_exceptions.InvalidStageMaxDownloadsError.from_consortium_exception(
        consortium_exception=staging_service_exceptions.InvalidStageMaxDownloadsError(
            max_downloads=0,
        ),
    )
)
_invalid_stage_allowed_listeners_error = stages_api_exceptions.InvalidStageAllowedListenersError.from_consortium_exception(
    consortium_exception=staging_service_exceptions.InvalidStageAllowedListenersError(),
)

# Assets (directory upload archive validation).
_archive_file_format_not_specified_error = (
    repository_api_exceptions.RepositoryDirectoryArchiveFileFormatNotSpecifiedError()
)
_invalid_archive_file_format_error = repository_api_exceptions.InvalidRepositoryDirectoryArchiveFileFormatError.from_consortium_exception(
    consortium_exception=repository_object_exceptions.InvalidRepositoryDirectoryArchiveFileFormatError(
        reason="<reason>",
    ),
)
_directory_file_not_archive_file_error = (
    repository_api_exceptions.RepositoryDirectoryFileNotArchiveFileError()
)

# Downloading a repository resource whose content has gone missing from the repository
# directory, alongside the generic server error every route already declares.
_unsynced_repository_resource_error = (
    repository_api_exceptions.UnsyncedRepositoryResourceError()
)
_internal_server_error = InternalServerError()


# Shared: a malformed UUID path parameter or an unprocessable request body. Declared on
# nearly every read/update/delete/lifecycle endpoint that takes a UUID path parameter.
RequestValidationErrorResponse = _create_union_response_model(
    "RequestValidationErrorResponse",
    (_invalid_uuid_error, _unprocessable_entity_error),
)

# Downloading a repository resource: the content may be missing from the repository
# directory, which is reported with its own code rather than as a bare server error.
RepositoryDownloadServerErrorResponse = _create_union_response_model(
    "RepositoryDownloadServerErrorResponse",
    (_internal_server_error, _unsynced_repository_resource_error),
)

# Tasking an agent: capability and option validation on top of the shared request errors.
AgentTaskingValidationErrorResponse = _create_union_response_model(
    "AgentTaskingValidationErrorResponse",
    (
        _invalid_uuid_error,
        _agent_capability_option_value_validation_error,
        _missing_required_agent_capability_option_error,
        _agent_capability_option_not_found_error,
        _agent_capability_not_found_error,
        _agent_capability_not_supported_error,
        _agent_capability_validating_function_error,
        _unprocessable_entity_error,
    ),
)

# Listener lifecycle conflicts.
ListenerStartConflictErrorResponse = _create_union_response_model(
    "ListenerStartConflictErrorResponse",
    (_listener_already_running_error, _listener_start_error),
)
ListenerStopConflictErrorResponse = _create_union_response_model(
    "ListenerStopConflictErrorResponse",
    (_listener_not_running_error, _listener_stop_error),
)

# Updating a listener: parameter validation on top of the shared request errors.
ListenerUpdateValidationErrorResponse = _create_union_response_model(
    "ListenerUpdateValidationErrorResponse",
    (
        _invalid_uuid_error,
        _invalid_listener_parameter_name_error,
        _invalid_listener_parameter_value_error,
        _missing_required_listener_template_option_error,
        _listener_template_validating_function_error,
        _unprocessable_entity_error,
    ),
)

# Agent generator lifecycle conflicts.
AgentGeneratorStartConflictErrorResponse = _create_union_response_model(
    "AgentGeneratorStartConflictErrorResponse",
    (_agent_generator_already_running_error, _agent_generator_start_error),
)
AgentGeneratorStopConflictErrorResponse = _create_union_response_model(
    "AgentGeneratorStopConflictErrorResponse",
    (_agent_generator_not_running_error, _agent_generator_stop_error),
)

# Updating an agent generator: parameter validation on top of the shared request errors.
AgentGeneratorUpdateValidationErrorResponse = _create_union_response_model(
    "AgentGeneratorUpdateValidationErrorResponse",
    (
        _invalid_uuid_error,
        _invalid_agent_generator_parameter_name_error,
        _invalid_agent_generator_parameter_value_error,
        _agent_template_validating_function_error,
        _unprocessable_entity_error,
    ),
)

# Creating an agent generator from a template: template option validation.
AgentTemplateOptionsValidationErrorResponse = _create_union_response_model(
    "AgentTemplateOptionsValidationErrorResponse",
    (
        _agent_template_option_value_error,
        _agent_template_option_not_found_error,
        _missing_required_agent_template_option_error,
        _agent_template_validating_function_error,
        _unprocessable_entity_error,
    ),
)

# Creating a listener from a template: template option validation.
ListenerTemplateOptionsValidationErrorResponse = _create_union_response_model(
    "ListenerTemplateOptionsValidationErrorResponse",
    (
        _listener_template_option_value_validation_error,
        _listener_template_option_not_found_error,
        _missing_required_listener_template_option_error,
        _listener_template_validating_function_error,
        _unprocessable_entity_error,
    ),
)

# Creating a user account: username, password, and role validation.
UserAccountCreationValidationErrorResponse = _create_union_response_model(
    "UserAccountCreationValidationErrorResponse",
    (
        _invalid_user_account_username_error,
        _empty_user_account_password_error,
        _user_account_password_too_long_error,
        _invalid_user_account_role_error,
        _unprocessable_entity_error,
    ),
)

# Updating one's own user account: no role change and no UUID path parameter.
OwnUserAccountUpdateValidationErrorResponse = _create_union_response_model(
    "OwnUserAccountUpdateValidationErrorResponse",
    (
        _user_account_username_already_exists_error,
        _invalid_user_account_username_error,
        _empty_user_account_password_error,
        _user_account_password_too_long_error,
        _unprocessable_entity_error,
    ),
)

# Updating a user account by id: adds role validation and the UUID path parameter.
UserAccountUpdateValidationErrorResponse = _create_union_response_model(
    "UserAccountUpdateValidationErrorResponse",
    (
        _user_account_username_already_exists_error,
        _invalid_user_account_username_error,
        _empty_user_account_password_error,
        _user_account_password_too_long_error,
        _invalid_user_account_role_error,
        _invalid_uuid_error,
        _unprocessable_entity_error,
    ),
)

# Creating a role: an empty name or a body that fails validation (such as an unknown
# permission).
RoleCreationValidationErrorResponse = _create_union_response_model(
    "RoleCreationValidationErrorResponse",
    (
        _empty_role_name_error,
        _unprocessable_entity_error,
    ),
)

# Updating a role by id: adds the UUID path parameter.
RoleUpdateValidationErrorResponse = _create_union_response_model(
    "RoleUpdateValidationErrorResponse",
    (
        _empty_role_name_error,
        _invalid_uuid_error,
        _unprocessable_entity_error,
    ),
)

# Uploading an asset directory: the archive file format could not be resolved or is not a
# supported archive.
AssetUploadArchiveFormatErrorResponse = _create_union_response_model(
    "AssetUploadArchiveFormatErrorResponse",
    (
        _archive_file_format_not_specified_error,
        _invalid_archive_file_format_error,
        _directory_file_not_archive_file_error,
    ),
)

# Credentials.
_empty_credential_secret_error = credentials_api_exceptions.EmptyCredentialSecretError.from_consortium_exception(
    consortium_exception=credentials_service_exceptions.EmptyCredentialSecretError(),
)
_invalid_credential_field_error = (
    credentials_api_exceptions.InvalidCredentialFieldError.from_consortium_exception(
        consortium_exception=credentials_service_exceptions.InvalidCredentialFieldError(
            field_name="<field_name>",
            reason="<reason>",
        ),
    )
)
_unknown_credential_agent_error = (
    credentials_api_exceptions.UnknownCredentialAgentError.from_consortium_exception(
        consortium_exception=agents_service_exceptions.AgentNotFoundError(
            agent_id="<agent_id>",
        ),
    )
)

# Ingesting a credential (single or batch): an empty secret, an invalid field, an unknown
# attributed agent, or a body that fails validation.
CredentialIngestValidationErrorResponse = _create_union_response_model(
    "CredentialIngestValidationErrorResponse",
    (
        _empty_credential_secret_error,
        _invalid_credential_field_error,
        _unknown_credential_agent_error,
        _unprocessable_entity_error,
    ),
)

# Listing credentials: a filter that the service refuses, or a parameter that fails
# validation.
CredentialListValidationErrorResponse = _create_union_response_model(
    "CredentialListValidationErrorResponse",
    (
        _invalid_credential_field_error,
        _unprocessable_entity_error,
    ),
)

# Updating a credential: an invalid field on top of the shared request errors.
CredentialUpdateValidationErrorResponse = _create_union_response_model(
    "CredentialUpdateValidationErrorResponse",
    (
        _invalid_credential_field_error,
        _invalid_uuid_error,
        _unprocessable_entity_error,
    ),
)

# Creating a stage: the backing payload/asset or an allowed listener may not exist.
StageCreationNotFoundErrorResponse = _create_union_response_model(
    "StageCreationNotFoundErrorResponse",
    (
        _stage_resource_not_found_error,
        _stage_listener_not_found_error,
    ),
)

# Creating a stage: invalid key, max_downloads, allowed_listener_ids, or request body.
StageCreationValidationErrorResponse = _create_union_response_model(
    "StageCreationValidationErrorResponse",
    (
        _invalid_stage_key_error,
        _invalid_stage_max_downloads_error,
        _invalid_stage_allowed_listeners_error,
        _unprocessable_entity_error,
    ),
)

# Updating a stage: the stage itself or an allowed listener may not exist.
StageUpdateNotFoundErrorResponse = _create_union_response_model(
    "StageUpdateNotFoundErrorResponse",
    (
        _stage_not_found_error,
        _stage_listener_not_found_error,
    ),
)

# Updating a stage: invalid UUID path parameter, field validation, or request body.
StageUpdateValidationErrorResponse = _create_union_response_model(
    "StageUpdateValidationErrorResponse",
    (
        _invalid_uuid_error,
        _invalid_stage_key_error,
        _invalid_stage_max_downloads_error,
        _invalid_stage_allowed_listeners_error,
        _unprocessable_entity_error,
    ),
)
