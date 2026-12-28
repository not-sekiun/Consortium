from google.protobuf import struct_pb2 as _struct_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class BuildStepState(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    BUILD_STEP_STATE_UNSPECIFIED: _ClassVar[BuildStepState]
    BUILD_STEP_STATE_RUNNING: _ClassVar[BuildStepState]
    BUILD_STEP_STATE_COMPLETED: _ClassVar[BuildStepState]
    BUILD_STEP_STATE_ERRORED: _ClassVar[BuildStepState]

class LogEntryType(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    LOG_ENTRY_TYPE_UNSPECIFIED: _ClassVar[LogEntryType]
    LOG_ENTRY_TYPE_INFO: _ClassVar[LogEntryType]
    LOG_ENTRY_TYPE_SUCCESS: _ClassVar[LogEntryType]
    LOG_ENTRY_TYPE_WARNING: _ClassVar[LogEntryType]
    LOG_ENTRY_TYPE_FAILURE: _ClassVar[LogEntryType]
    LOG_ENTRY_TYPE_ERROR: _ClassVar[LogEntryType]
    LOG_ENTRY_TYPE_ARTIFACT: _ClassVar[LogEntryType]

class ValueType(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    VALUE_TYPE_UNSPECIFIED: _ClassVar[ValueType]
    VALUE_TYPE_STRING: _ClassVar[ValueType]
    VALUE_TYPE_INTEGER: _ClassVar[ValueType]
    VALUE_TYPE_FLOAT: _ClassVar[ValueType]
    VALUE_TYPE_BOOLEAN: _ClassVar[ValueType]
BUILD_STEP_STATE_UNSPECIFIED: BuildStepState
BUILD_STEP_STATE_RUNNING: BuildStepState
BUILD_STEP_STATE_COMPLETED: BuildStepState
BUILD_STEP_STATE_ERRORED: BuildStepState
LOG_ENTRY_TYPE_UNSPECIFIED: LogEntryType
LOG_ENTRY_TYPE_INFO: LogEntryType
LOG_ENTRY_TYPE_SUCCESS: LogEntryType
LOG_ENTRY_TYPE_WARNING: LogEntryType
LOG_ENTRY_TYPE_FAILURE: LogEntryType
LOG_ENTRY_TYPE_ERROR: LogEntryType
LOG_ENTRY_TYPE_ARTIFACT: LogEntryType
VALUE_TYPE_UNSPECIFIED: ValueType
VALUE_TYPE_STRING: ValueType
VALUE_TYPE_INTEGER: ValueType
VALUE_TYPE_FLOAT: ValueType
VALUE_TYPE_BOOLEAN: ValueType

class ProviderEvent(_message.Message):
    __slots__ = ("hello", "heartbeat", "register_agent_template", "unregister_agent_template", "register_listener_template", "unregister_listener_template", "start_agent_generator_ack", "stop_agent_generator_ack", "start_listener_ack", "stop_listener_ack", "build_step_update", "agent_generator_log_entry", "agent_generator_progress", "agent_generator_finished", "listener_log_entry", "listener_finished")
    HELLO_FIELD_NUMBER: _ClassVar[int]
    HEARTBEAT_FIELD_NUMBER: _ClassVar[int]
    REGISTER_AGENT_TEMPLATE_FIELD_NUMBER: _ClassVar[int]
    UNREGISTER_AGENT_TEMPLATE_FIELD_NUMBER: _ClassVar[int]
    REGISTER_LISTENER_TEMPLATE_FIELD_NUMBER: _ClassVar[int]
    UNREGISTER_LISTENER_TEMPLATE_FIELD_NUMBER: _ClassVar[int]
    START_AGENT_GENERATOR_ACK_FIELD_NUMBER: _ClassVar[int]
    STOP_AGENT_GENERATOR_ACK_FIELD_NUMBER: _ClassVar[int]
    START_LISTENER_ACK_FIELD_NUMBER: _ClassVar[int]
    STOP_LISTENER_ACK_FIELD_NUMBER: _ClassVar[int]
    BUILD_STEP_UPDATE_FIELD_NUMBER: _ClassVar[int]
    AGENT_GENERATOR_LOG_ENTRY_FIELD_NUMBER: _ClassVar[int]
    AGENT_GENERATOR_PROGRESS_FIELD_NUMBER: _ClassVar[int]
    AGENT_GENERATOR_FINISHED_FIELD_NUMBER: _ClassVar[int]
    LISTENER_LOG_ENTRY_FIELD_NUMBER: _ClassVar[int]
    LISTENER_FINISHED_FIELD_NUMBER: _ClassVar[int]
    hello: ProviderHello
    heartbeat: Heartbeat
    register_agent_template: RegisterAgentTemplate
    unregister_agent_template: UnregisterAgentTemplate
    register_listener_template: RegisterListenerTemplate
    unregister_listener_template: UnregisterListenerTemplate
    start_agent_generator_ack: StartAgentGeneratorAck
    stop_agent_generator_ack: StopAgentGeneratorAck
    start_listener_ack: StartListenerAck
    stop_listener_ack: StopListenerAck
    build_step_update: BuildStepUpdate
    agent_generator_log_entry: AgentGeneratorLogEntry
    agent_generator_progress: AgentGeneratorProgress
    agent_generator_finished: AgentGeneratorFinished
    listener_log_entry: ListenerLogEntry
    listener_finished: ListenerFinished
    def __init__(self, hello: _Optional[_Union[ProviderHello, _Mapping]] = ..., heartbeat: _Optional[_Union[Heartbeat, _Mapping]] = ..., register_agent_template: _Optional[_Union[RegisterAgentTemplate, _Mapping]] = ..., unregister_agent_template: _Optional[_Union[UnregisterAgentTemplate, _Mapping]] = ..., register_listener_template: _Optional[_Union[RegisterListenerTemplate, _Mapping]] = ..., unregister_listener_template: _Optional[_Union[UnregisterListenerTemplate, _Mapping]] = ..., start_agent_generator_ack: _Optional[_Union[StartAgentGeneratorAck, _Mapping]] = ..., stop_agent_generator_ack: _Optional[_Union[StopAgentGeneratorAck, _Mapping]] = ..., start_listener_ack: _Optional[_Union[StartListenerAck, _Mapping]] = ..., stop_listener_ack: _Optional[_Union[StopListenerAck, _Mapping]] = ..., build_step_update: _Optional[_Union[BuildStepUpdate, _Mapping]] = ..., agent_generator_log_entry: _Optional[_Union[AgentGeneratorLogEntry, _Mapping]] = ..., agent_generator_progress: _Optional[_Union[AgentGeneratorProgress, _Mapping]] = ..., agent_generator_finished: _Optional[_Union[AgentGeneratorFinished, _Mapping]] = ..., listener_log_entry: _Optional[_Union[ListenerLogEntry, _Mapping]] = ..., listener_finished: _Optional[_Union[ListenerFinished, _Mapping]] = ...) -> None: ...

class ServerCommand(_message.Message):
    __slots__ = ("welcome", "register_agent_template_ack", "register_listener_template_ack", "start_agent_generator", "stop_agent_generator", "cancel_agent_generator", "start_listener", "stop_listener", "cancel_listener")
    WELCOME_FIELD_NUMBER: _ClassVar[int]
    REGISTER_AGENT_TEMPLATE_ACK_FIELD_NUMBER: _ClassVar[int]
    REGISTER_LISTENER_TEMPLATE_ACK_FIELD_NUMBER: _ClassVar[int]
    START_AGENT_GENERATOR_FIELD_NUMBER: _ClassVar[int]
    STOP_AGENT_GENERATOR_FIELD_NUMBER: _ClassVar[int]
    CANCEL_AGENT_GENERATOR_FIELD_NUMBER: _ClassVar[int]
    START_LISTENER_FIELD_NUMBER: _ClassVar[int]
    STOP_LISTENER_FIELD_NUMBER: _ClassVar[int]
    CANCEL_LISTENER_FIELD_NUMBER: _ClassVar[int]
    welcome: Welcome
    register_agent_template_ack: RegisterAgentTemplateAck
    register_listener_template_ack: RegisterListenerTemplateAck
    start_agent_generator: StartAgentGenerator
    stop_agent_generator: StopAgentGenerator
    cancel_agent_generator: CancelAgentGenerator
    start_listener: StartListener
    stop_listener: StopListener
    cancel_listener: CancelListener
    def __init__(self, welcome: _Optional[_Union[Welcome, _Mapping]] = ..., register_agent_template_ack: _Optional[_Union[RegisterAgentTemplateAck, _Mapping]] = ..., register_listener_template_ack: _Optional[_Union[RegisterListenerTemplateAck, _Mapping]] = ..., start_agent_generator: _Optional[_Union[StartAgentGenerator, _Mapping]] = ..., stop_agent_generator: _Optional[_Union[StopAgentGenerator, _Mapping]] = ..., cancel_agent_generator: _Optional[_Union[CancelAgentGenerator, _Mapping]] = ..., start_listener: _Optional[_Union[StartListener, _Mapping]] = ..., stop_listener: _Optional[_Union[StopListener, _Mapping]] = ..., cancel_listener: _Optional[_Union[CancelListener, _Mapping]] = ...) -> None: ...

class ProviderHello(_message.Message):
    __slots__ = ("provider_name", "protocol_version")
    PROVIDER_NAME_FIELD_NUMBER: _ClassVar[int]
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    provider_name: str
    protocol_version: str
    def __init__(self, provider_name: _Optional[str] = ..., protocol_version: _Optional[str] = ...) -> None: ...

class Welcome(_message.Message):
    __slots__ = ("heartbeat_timeout_seconds",)
    HEARTBEAT_TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    heartbeat_timeout_seconds: float
    def __init__(self, heartbeat_timeout_seconds: _Optional[float] = ...) -> None: ...

class Heartbeat(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class RegisterAgentTemplate(_message.Message):
    __slots__ = ("label", "name", "description", "version", "compatible_framework_version", "authors", "agent_type", "compatible_listener_types", "options", "build_steps")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    COMPATIBLE_FRAMEWORK_VERSION_FIELD_NUMBER: _ClassVar[int]
    AUTHORS_FIELD_NUMBER: _ClassVar[int]
    AGENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    COMPATIBLE_LISTENER_TYPES_FIELD_NUMBER: _ClassVar[int]
    OPTIONS_FIELD_NUMBER: _ClassVar[int]
    BUILD_STEPS_FIELD_NUMBER: _ClassVar[int]
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: _containers.RepeatedScalarFieldContainer[str]
    agent_type: str
    compatible_listener_types: _containers.RepeatedScalarFieldContainer[str]
    options: _containers.RepeatedCompositeFieldContainer[OptionSpec]
    build_steps: _containers.RepeatedCompositeFieldContainer[BuildStepSpec]
    def __init__(self, label: _Optional[str] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., version: _Optional[str] = ..., compatible_framework_version: _Optional[str] = ..., authors: _Optional[_Iterable[str]] = ..., agent_type: _Optional[str] = ..., compatible_listener_types: _Optional[_Iterable[str]] = ..., options: _Optional[_Iterable[_Union[OptionSpec, _Mapping]]] = ..., build_steps: _Optional[_Iterable[_Union[BuildStepSpec, _Mapping]]] = ...) -> None: ...

class BuildStepSpec(_message.Message):
    __slots__ = ("name", "description")
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    name: str
    description: str
    def __init__(self, name: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class RegisterAgentTemplateAck(_message.Message):
    __slots__ = ("label", "accepted", "error_message")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    label: str
    accepted: bool
    error_message: str
    def __init__(self, label: _Optional[str] = ..., accepted: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class UnregisterAgentTemplate(_message.Message):
    __slots__ = ("label",)
    LABEL_FIELD_NUMBER: _ClassVar[int]
    label: str
    def __init__(self, label: _Optional[str] = ...) -> None: ...

class RegisterListenerTemplate(_message.Message):
    __slots__ = ("label", "name", "description", "version", "compatible_framework_version", "authors", "listener_type", "options")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    COMPATIBLE_FRAMEWORK_VERSION_FIELD_NUMBER: _ClassVar[int]
    AUTHORS_FIELD_NUMBER: _ClassVar[int]
    LISTENER_TYPE_FIELD_NUMBER: _ClassVar[int]
    OPTIONS_FIELD_NUMBER: _ClassVar[int]
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: _containers.RepeatedScalarFieldContainer[str]
    listener_type: str
    options: _containers.RepeatedCompositeFieldContainer[OptionSpec]
    def __init__(self, label: _Optional[str] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., version: _Optional[str] = ..., compatible_framework_version: _Optional[str] = ..., authors: _Optional[_Iterable[str]] = ..., listener_type: _Optional[str] = ..., options: _Optional[_Iterable[_Union[OptionSpec, _Mapping]]] = ...) -> None: ...

class RegisterListenerTemplateAck(_message.Message):
    __slots__ = ("label", "accepted", "error_message")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    label: str
    accepted: bool
    error_message: str
    def __init__(self, label: _Optional[str] = ..., accepted: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class UnregisterListenerTemplate(_message.Message):
    __slots__ = ("label",)
    LABEL_FIELD_NUMBER: _ClassVar[int]
    label: str
    def __init__(self, label: _Optional[str] = ...) -> None: ...

class StartAgentGenerator(_message.Message):
    __slots__ = ("run_id", "template_label", "payload_id", "parameters")
    class ParametersEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: OptionValue
        def __init__(self, key: _Optional[str] = ..., value: _Optional[_Union[OptionValue, _Mapping]] = ...) -> None: ...
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    TEMPLATE_LABEL_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_ID_FIELD_NUMBER: _ClassVar[int]
    PARAMETERS_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    template_label: str
    payload_id: str
    parameters: _containers.MessageMap[str, OptionValue]
    def __init__(self, run_id: _Optional[str] = ..., template_label: _Optional[str] = ..., payload_id: _Optional[str] = ..., parameters: _Optional[_Mapping[str, OptionValue]] = ...) -> None: ...

class StartAgentGeneratorAck(_message.Message):
    __slots__ = ("run_id", "accepted", "error_message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    accepted: bool
    error_message: str
    def __init__(self, run_id: _Optional[str] = ..., accepted: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class StopAgentGenerator(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class StopAgentGeneratorAck(_message.Message):
    __slots__ = ("run_id", "accepted", "error_message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    accepted: bool
    error_message: str
    def __init__(self, run_id: _Optional[str] = ..., accepted: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class CancelAgentGenerator(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class StartListener(_message.Message):
    __slots__ = ("run_id", "template_label", "parameters")
    class ParametersEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: OptionValue
        def __init__(self, key: _Optional[str] = ..., value: _Optional[_Union[OptionValue, _Mapping]] = ...) -> None: ...
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    TEMPLATE_LABEL_FIELD_NUMBER: _ClassVar[int]
    PARAMETERS_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    template_label: str
    parameters: _containers.MessageMap[str, OptionValue]
    def __init__(self, run_id: _Optional[str] = ..., template_label: _Optional[str] = ..., parameters: _Optional[_Mapping[str, OptionValue]] = ...) -> None: ...

class StartListenerAck(_message.Message):
    __slots__ = ("run_id", "accepted", "error_message", "endpoint")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    ENDPOINT_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    accepted: bool
    error_message: str
    endpoint: str
    def __init__(self, run_id: _Optional[str] = ..., accepted: _Optional[bool] = ..., error_message: _Optional[str] = ..., endpoint: _Optional[str] = ...) -> None: ...

class StopListener(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class StopListenerAck(_message.Message):
    __slots__ = ("run_id", "accepted", "error_message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    accepted: bool
    error_message: str
    def __init__(self, run_id: _Optional[str] = ..., accepted: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class CancelListener(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class BuildStepUpdate(_message.Message):
    __slots__ = ("run_id", "step_name", "state", "error_message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    STEP_NAME_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    step_name: str
    state: BuildStepState
    error_message: str
    def __init__(self, run_id: _Optional[str] = ..., step_name: _Optional[str] = ..., state: _Optional[_Union[BuildStepState, str]] = ..., error_message: _Optional[str] = ...) -> None: ...

class AgentGeneratorLogEntry(_message.Message):
    __slots__ = ("run_id", "type", "message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    type: LogEntryType
    message: str
    def __init__(self, run_id: _Optional[str] = ..., type: _Optional[_Union[LogEntryType, str]] = ..., message: _Optional[str] = ...) -> None: ...

class AgentGeneratorProgress(_message.Message):
    __slots__ = ("run_id", "percent_complete", "message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    PERCENT_COMPLETE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    percent_complete: float
    message: str
    def __init__(self, run_id: _Optional[str] = ..., percent_complete: _Optional[float] = ..., message: _Optional[str] = ...) -> None: ...

class AgentGeneratorFinished(_message.Message):
    __slots__ = ("run_id", "success", "error_message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    success: bool
    error_message: str
    def __init__(self, run_id: _Optional[str] = ..., success: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class ListenerLogEntry(_message.Message):
    __slots__ = ("run_id", "type", "message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    type: LogEntryType
    message: str
    def __init__(self, run_id: _Optional[str] = ..., type: _Optional[_Union[LogEntryType, str]] = ..., message: _Optional[str] = ...) -> None: ...

class ListenerFinished(_message.Message):
    __slots__ = ("run_id", "success", "error_message")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    success: bool
    error_message: str
    def __init__(self, run_id: _Optional[str] = ..., success: _Optional[bool] = ..., error_message: _Optional[str] = ...) -> None: ...

class OptionSpec(_message.Message):
    __slots__ = ("name", "description", "required", "single_value", "list_value", "choice_value", "toggleable_choices_value", "dictionary_value")
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FIELD_NUMBER: _ClassVar[int]
    SINGLE_VALUE_FIELD_NUMBER: _ClassVar[int]
    LIST_VALUE_FIELD_NUMBER: _ClassVar[int]
    CHOICE_VALUE_FIELD_NUMBER: _ClassVar[int]
    TOGGLEABLE_CHOICES_VALUE_FIELD_NUMBER: _ClassVar[int]
    DICTIONARY_VALUE_FIELD_NUMBER: _ClassVar[int]
    name: str
    description: str
    required: bool
    single_value: SingleValueOption
    list_value: ListValueOption
    choice_value: ChoiceValueOption
    toggleable_choices_value: ToggleableChoicesValueOption
    dictionary_value: DictionaryValueOption
    def __init__(self, name: _Optional[str] = ..., description: _Optional[str] = ..., required: _Optional[bool] = ..., single_value: _Optional[_Union[SingleValueOption, _Mapping]] = ..., list_value: _Optional[_Union[ListValueOption, _Mapping]] = ..., choice_value: _Optional[_Union[ChoiceValueOption, _Mapping]] = ..., toggleable_choices_value: _Optional[_Union[ToggleableChoicesValueOption, _Mapping]] = ..., dictionary_value: _Optional[_Union[DictionaryValueOption, _Mapping]] = ...) -> None: ...

class SingleValueOption(_message.Message):
    __slots__ = ("default_value", "constraints")
    DEFAULT_VALUE_FIELD_NUMBER: _ClassVar[int]
    CONSTRAINTS_FIELD_NUMBER: _ClassVar[int]
    default_value: Primitive
    constraints: PrimitiveConstraints
    def __init__(self, default_value: _Optional[_Union[Primitive, _Mapping]] = ..., constraints: _Optional[_Union[PrimitiveConstraints, _Mapping]] = ...) -> None: ...

class ListValueOption(_message.Message):
    __slots__ = ("default_value", "constraints", "allow_duplicates", "minimum_elements", "maximum_elements")
    DEFAULT_VALUE_FIELD_NUMBER: _ClassVar[int]
    CONSTRAINTS_FIELD_NUMBER: _ClassVar[int]
    ALLOW_DUPLICATES_FIELD_NUMBER: _ClassVar[int]
    MINIMUM_ELEMENTS_FIELD_NUMBER: _ClassVar[int]
    MAXIMUM_ELEMENTS_FIELD_NUMBER: _ClassVar[int]
    default_value: PrimitiveList
    constraints: PrimitiveConstraints
    allow_duplicates: bool
    minimum_elements: int
    maximum_elements: int
    def __init__(self, default_value: _Optional[_Union[PrimitiveList, _Mapping]] = ..., constraints: _Optional[_Union[PrimitiveConstraints, _Mapping]] = ..., allow_duplicates: _Optional[bool] = ..., minimum_elements: _Optional[int] = ..., maximum_elements: _Optional[int] = ...) -> None: ...

class ChoiceValueOption(_message.Message):
    __slots__ = ("default_value", "available_values")
    DEFAULT_VALUE_FIELD_NUMBER: _ClassVar[int]
    AVAILABLE_VALUES_FIELD_NUMBER: _ClassVar[int]
    default_value: Primitive
    available_values: _containers.RepeatedCompositeFieldContainer[Primitive]
    def __init__(self, default_value: _Optional[_Union[Primitive, _Mapping]] = ..., available_values: _Optional[_Iterable[_Union[Primitive, _Mapping]]] = ...) -> None: ...

class ToggleableChoicesValueOption(_message.Message):
    __slots__ = ("default_value", "available_values")
    class DefaultValueEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: bool
        def __init__(self, key: _Optional[str] = ..., value: _Optional[bool] = ...) -> None: ...
    DEFAULT_VALUE_FIELD_NUMBER: _ClassVar[int]
    AVAILABLE_VALUES_FIELD_NUMBER: _ClassVar[int]
    default_value: _containers.ScalarMap[str, bool]
    available_values: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, default_value: _Optional[_Mapping[str, bool]] = ..., available_values: _Optional[_Iterable[str]] = ...) -> None: ...

class DictionaryValueOption(_message.Message):
    __slots__ = ("default_value", "key_regex", "value_type", "value_regex")
    DEFAULT_VALUE_FIELD_NUMBER: _ClassVar[int]
    KEY_REGEX_FIELD_NUMBER: _ClassVar[int]
    VALUE_TYPE_FIELD_NUMBER: _ClassVar[int]
    VALUE_REGEX_FIELD_NUMBER: _ClassVar[int]
    default_value: PrimitiveMap
    key_regex: str
    value_type: ValueType
    value_regex: str
    def __init__(self, default_value: _Optional[_Union[PrimitiveMap, _Mapping]] = ..., key_regex: _Optional[str] = ..., value_type: _Optional[_Union[ValueType, str]] = ..., value_regex: _Optional[str] = ...) -> None: ...

class PrimitiveConstraints(_message.Message):
    __slots__ = ("value_type", "minimum_length", "maximum_length", "regex", "greater_than", "less_than", "greater_than_or_equal_to", "less_than_or_equal_to")
    VALUE_TYPE_FIELD_NUMBER: _ClassVar[int]
    MINIMUM_LENGTH_FIELD_NUMBER: _ClassVar[int]
    MAXIMUM_LENGTH_FIELD_NUMBER: _ClassVar[int]
    REGEX_FIELD_NUMBER: _ClassVar[int]
    GREATER_THAN_FIELD_NUMBER: _ClassVar[int]
    LESS_THAN_FIELD_NUMBER: _ClassVar[int]
    GREATER_THAN_OR_EQUAL_TO_FIELD_NUMBER: _ClassVar[int]
    LESS_THAN_OR_EQUAL_TO_FIELD_NUMBER: _ClassVar[int]
    value_type: ValueType
    minimum_length: int
    maximum_length: int
    regex: str
    greater_than: float
    less_than: float
    greater_than_or_equal_to: float
    less_than_or_equal_to: float
    def __init__(self, value_type: _Optional[_Union[ValueType, str]] = ..., minimum_length: _Optional[int] = ..., maximum_length: _Optional[int] = ..., regex: _Optional[str] = ..., greater_than: _Optional[float] = ..., less_than: _Optional[float] = ..., greater_than_or_equal_to: _Optional[float] = ..., less_than_or_equal_to: _Optional[float] = ...) -> None: ...

class Primitive(_message.Message):
    __slots__ = ("string_value", "integer_value", "float_value", "boolean_value")
    STRING_VALUE_FIELD_NUMBER: _ClassVar[int]
    INTEGER_VALUE_FIELD_NUMBER: _ClassVar[int]
    FLOAT_VALUE_FIELD_NUMBER: _ClassVar[int]
    BOOLEAN_VALUE_FIELD_NUMBER: _ClassVar[int]
    string_value: str
    integer_value: int
    float_value: float
    boolean_value: bool
    def __init__(self, string_value: _Optional[str] = ..., integer_value: _Optional[int] = ..., float_value: _Optional[float] = ..., boolean_value: _Optional[bool] = ...) -> None: ...

class PrimitiveList(_message.Message):
    __slots__ = ("values",)
    VALUES_FIELD_NUMBER: _ClassVar[int]
    values: _containers.RepeatedCompositeFieldContainer[Primitive]
    def __init__(self, values: _Optional[_Iterable[_Union[Primitive, _Mapping]]] = ...) -> None: ...

class PrimitiveMap(_message.Message):
    __slots__ = ("values",)
    class ValuesEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: Primitive
        def __init__(self, key: _Optional[str] = ..., value: _Optional[_Union[Primitive, _Mapping]] = ...) -> None: ...
    VALUES_FIELD_NUMBER: _ClassVar[int]
    values: _containers.MessageMap[str, Primitive]
    def __init__(self, values: _Optional[_Mapping[str, Primitive]] = ...) -> None: ...

class OptionValue(_message.Message):
    __slots__ = ("primitive", "list", "map")
    PRIMITIVE_FIELD_NUMBER: _ClassVar[int]
    LIST_FIELD_NUMBER: _ClassVar[int]
    MAP_FIELD_NUMBER: _ClassVar[int]
    primitive: Primitive
    list: PrimitiveList
    map: PrimitiveMap
    def __init__(self, primitive: _Optional[_Union[Primitive, _Mapping]] = ..., list: _Optional[_Union[PrimitiveList, _Mapping]] = ..., map: _Optional[_Union[PrimitiveMap, _Mapping]] = ...) -> None: ...

class UploadPayloadRequest(_message.Message):
    __slots__ = ("header", "chunk")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    CHUNK_FIELD_NUMBER: _ClassVar[int]
    header: UploadPayloadHeader
    chunk: bytes
    def __init__(self, header: _Optional[_Union[UploadPayloadHeader, _Mapping]] = ..., chunk: _Optional[bytes] = ...) -> None: ...

class UploadPayloadHeader(_message.Message):
    __slots__ = ("run_id", "name", "description", "archive_format", "sha256_hex", "payload_data")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    ARCHIVE_FORMAT_FIELD_NUMBER: _ClassVar[int]
    SHA256_HEX_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_DATA_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    name: str
    description: str
    archive_format: str
    sha256_hex: str
    payload_data: _struct_pb2.Struct
    def __init__(self, run_id: _Optional[str] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., archive_format: _Optional[str] = ..., sha256_hex: _Optional[str] = ..., payload_data: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ...) -> None: ...

class UploadPayloadResponse(_message.Message):
    __slots__ = ("bytes_received",)
    BYTES_RECEIVED_FIELD_NUMBER: _ClassVar[int]
    bytes_received: int
    def __init__(self, bytes_received: _Optional[int] = ...) -> None: ...

class RegisterAgentRequest(_message.Message):
    __slots__ = ("run_id", "message_json")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_JSON_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    message_json: bytes
    def __init__(self, run_id: _Optional[str] = ..., message_json: _Optional[bytes] = ...) -> None: ...

class RegisterAgentResponse(_message.Message):
    __slots__ = ("agent_id",)
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    agent_id: str
    def __init__(self, agent_id: _Optional[str] = ...) -> None: ...

class GetNextTaskMessageRequest(_message.Message):
    __slots__ = ("run_id", "agent_id", "timeout_seconds")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    agent_id: str
    timeout_seconds: float
    def __init__(self, run_id: _Optional[str] = ..., agent_id: _Optional[str] = ..., timeout_seconds: _Optional[float] = ...) -> None: ...

class TaskMessagePart(_message.Message):
    __slots__ = ("header", "chunk")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    CHUNK_FIELD_NUMBER: _ClassVar[int]
    header: TaskMessageHeader
    chunk: bytes
    def __init__(self, header: _Optional[_Union[TaskMessageHeader, _Mapping]] = ..., chunk: _Optional[bytes] = ...) -> None: ...

class TaskMessageHeader(_message.Message):
    __slots__ = ("message_json", "payload")
    MESSAGE_JSON_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    message_json: bytes
    payload: AgentPayload
    def __init__(self, message_json: _Optional[bytes] = ..., payload: _Optional[_Union[AgentPayload, _Mapping]] = ...) -> None: ...

class SubmitTaskMessageRequest(_message.Message):
    __slots__ = ("header", "chunk")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    CHUNK_FIELD_NUMBER: _ClassVar[int]
    header: SubmitTaskMessageHeader
    chunk: bytes
    def __init__(self, header: _Optional[_Union[SubmitTaskMessageHeader, _Mapping]] = ..., chunk: _Optional[bytes] = ...) -> None: ...

class SubmitTaskMessageHeader(_message.Message):
    __slots__ = ("run_id", "agent_id", "message_json", "payload")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_JSON_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    agent_id: str
    message_json: bytes
    payload: AgentPayload
    def __init__(self, run_id: _Optional[str] = ..., agent_id: _Optional[str] = ..., message_json: _Optional[bytes] = ..., payload: _Optional[_Union[AgentPayload, _Mapping]] = ...) -> None: ...

class AgentPayload(_message.Message):
    __slots__ = ("filename", "content_type")
    FILENAME_FIELD_NUMBER: _ClassVar[int]
    CONTENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    filename: str
    content_type: str
    def __init__(self, filename: _Optional[str] = ..., content_type: _Optional[str] = ...) -> None: ...

class SubmitTaskMessageResponse(_message.Message):
    __slots__ = ("delivered",)
    DELIVERED_FIELD_NUMBER: _ClassVar[int]
    delivered: bool
    def __init__(self, delivered: _Optional[bool] = ...) -> None: ...

class ConsumeStageRequest(_message.Message):
    __slots__ = ("run_id", "identifier", "metadata_json")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    IDENTIFIER_FIELD_NUMBER: _ClassVar[int]
    METADATA_JSON_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    identifier: str
    metadata_json: bytes
    def __init__(self, run_id: _Optional[str] = ..., identifier: _Optional[str] = ..., metadata_json: _Optional[bytes] = ...) -> None: ...

class StagePart(_message.Message):
    __slots__ = ("header", "chunk")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    CHUNK_FIELD_NUMBER: _ClassVar[int]
    header: StageHeader
    chunk: bytes
    def __init__(self, header: _Optional[_Union[StageHeader, _Mapping]] = ..., chunk: _Optional[bytes] = ...) -> None: ...

class StageHeader(_message.Message):
    __slots__ = ("stage_id", "size", "filename", "content_type", "is_archive", "key")
    STAGE_ID_FIELD_NUMBER: _ClassVar[int]
    SIZE_FIELD_NUMBER: _ClassVar[int]
    FILENAME_FIELD_NUMBER: _ClassVar[int]
    CONTENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    IS_ARCHIVE_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    stage_id: str
    size: int
    filename: str
    content_type: str
    is_archive: bool
    key: str
    def __init__(self, stage_id: _Optional[str] = ..., size: _Optional[int] = ..., filename: _Optional[str] = ..., content_type: _Optional[str] = ..., is_archive: _Optional[bool] = ..., key: _Optional[str] = ...) -> None: ...
