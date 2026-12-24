from typing import Any

from consortium.framework.framework_types import Primitive, PrimitiveType
from consortium.framework.options import (
    ChoiceValueOption,
    DictionaryValueOption,
    ListValueOption,
    SingleValueOption,
    ToggleableChoicesValueOption,
)
from consortium.server.grpc.generated import generator_provider_pb2 as pb2

type Option = (
    SingleValueOption
    | ListValueOption
    | ChoiceValueOption
    | ToggleableChoicesValueOption
    | DictionaryValueOption
)

_VALUE_TYPES: dict[int, PrimitiveType | None] = {
    pb2.VALUE_TYPE_UNSPECIFIED: None,
    pb2.VALUE_TYPE_STRING: str,
    pb2.VALUE_TYPE_INTEGER: int,
    pb2.VALUE_TYPE_FLOAT: float,
    pb2.VALUE_TYPE_BOOLEAN: bool,
}


# Raises a ValueError for a message that does not describe an option, and the framework's
# own errors for an option that is not valid, such as one without a name.
def option_from_message(spec: pb2.OptionSpec) -> Option:
    common: dict[str, Any] = {
        "name": spec.name,
        "description": spec.description,
        "required": spec.required,
    }
    match spec.WhichOneof("type"):
        case "single_value":
            option = spec.single_value
            return SingleValueOption(
                **common,
                default_value=_default_primitive(message=option),
                **_constraints(message=option.constraints),
            )
        case "list_value":
            option = spec.list_value
            return ListValueOption(
                **common,
                default_value=(
                    [_primitive(message=value) for value in option.default_value.values]
                    if option.HasField("default_value")
                    else None
                ),
                allow_duplicates=option.allow_duplicates,
                **_constraints(message=option.constraints),
                minimum_elements=_optional(message=option, field="minimum_elements"),
                maximum_elements=_optional(message=option, field="maximum_elements"),
            )
        case "choice_value":
            option = spec.choice_value
            return ChoiceValueOption(
                **common,
                available_values={
                    _primitive(message=value) for value in option.available_values
                },
                default_value=_default_primitive(message=option),
            )
        case "toggleable_choices_value":
            option = spec.toggleable_choices_value
            return ToggleableChoicesValueOption(
                **common,
                available_values=set(option.available_values),
                # A map is never absent, only empty.
                default_value=dict(option.default_value) or None,
            )
        case "dictionary_value":
            option = spec.dictionary_value
            return DictionaryValueOption(
                **common,
                default_value=(
                    {
                        key: _primitive(message=value)
                        for key, value in option.default_value.values.items()
                    }
                    if option.HasField("default_value")
                    else None
                ),
                key_validating_regex=_optional(message=option, field="key_regex"),
                value_type=_value_type(value_type=option.value_type),
                value_validating_regex=_optional(message=option, field="value_regex"),
            )
        case _:
            raise ValueError(f"The option '{spec.name}' has no type.")


# The value has to be valid for the option. Raises a ValueError for an integer that does
# not fit in 64 bits.
def option_value_to_message(option: Option, value: Any) -> pb2.OptionValue:
    if isinstance(option, ChoiceValueOption):
        # The choice as the provider declared it: 2 also selects 2.0.
        choice = next(
            choice
            for choice in option.available_values
            if choice == value and isinstance(choice, bool) == isinstance(value, bool)
        )
        return pb2.OptionValue(
            primitive=_primitive_to_message(value=choice, value_type=None)
        )
    if isinstance(option, ToggleableChoicesValueOption):
        value_type = bool
    else:
        value_type = option.value_type
    if isinstance(value, list):
        return pb2.OptionValue(
            list=pb2.PrimitiveList(
                values=[
                    _primitive_to_message(value=item, value_type=value_type)
                    for item in value
                ]
            )
        )
    if isinstance(value, dict):
        return pb2.OptionValue(
            map=pb2.PrimitiveMap(
                values={
                    key: _primitive_to_message(value=item, value_type=value_type)
                    for key, item in value.items()
                }
            )
        )
    return pb2.OptionValue(
        primitive=_primitive_to_message(value=value, value_type=value_type)
    )


def _primitive_to_message(
    value: Primitive, value_type: PrimitiveType | None
) -> pb2.Primitive:
    # A float option accepts 5, but the provider reads the float field.
    if value_type is float or isinstance(value, float):
        return pb2.Primitive(float_value=float(value))
    # Before int, which bool is a subclass of.
    if isinstance(value, bool):
        return pb2.Primitive(boolean_value=value)
    if isinstance(value, int):
        return pb2.Primitive(integer_value=value)
    return pb2.Primitive(string_value=value)


def _primitive(message: pb2.Primitive) -> Primitive:
    field = message.WhichOneof("value")
    if field is None:
        raise ValueError("A value has no type.")
    return getattr(message, field)


def _default_primitive(
    message: pb2.SingleValueOption | pb2.ChoiceValueOption,
) -> Primitive | None:
    if not message.HasField("default_value"):
        return None
    return _primitive(message=message.default_value)


def _optional(message: Any, field: str) -> Any:
    return getattr(message, field) if message.HasField(field) else None


# An enum field also accepts numbers that this version of the contract does not have.
def _value_type(value_type: int) -> PrimitiveType | None:
    if value_type not in _VALUE_TYPES:
        raise ValueError(f"The value type {value_type} does not exist.")
    return _VALUE_TYPES[value_type]


def _constraints(message: pb2.PrimitiveConstraints) -> dict[str, Any]:
    return {
        "value_type": _value_type(value_type=message.value_type),
        "minimum_length": _optional(message=message, field="minimum_length"),
        "maximum_length": _optional(message=message, field="maximum_length"),
        "greater_than": _optional(message=message, field="greater_than"),
        "less_than": _optional(message=message, field="less_than"),
        "greater_than_or_equal_to": _optional(
            message=message, field="greater_than_or_equal_to"
        ),
        "less_than_or_equal_to": _optional(
            message=message, field="less_than_or_equal_to"
        ),
        "validating_regex": _optional(message=message, field="regex"),
    }
