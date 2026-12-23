"""Option definitions exposed by templates and capabilities.

`option_type` selects the model for each definition. A `validating_function`
field contains the validator's documentation, an empty string for an
undocumented validator, or `None` when no validator is set.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from consortium.api.models.enums import OptionType

# Type alias for primitive values in options
type Primitive = str | int | float | bool


class SingleValueOptionModel(BaseModel):
    """Constraints and default for a single string, number or boolean."""

    name: str
    description: str
    required: bool
    default_value: Primitive | None
    value_type: Literal["str", "int", "float", "bool"] | None
    minimum_length: int | None
    maximum_length: int | None
    greater_than: int | float | None
    less_than: int | float | None
    greater_than_or_equal_to: int | float | None
    less_than_or_equal_to: int | float | None
    validating_regex: str | None
    validating_function: str | None
    option_type: Literal[OptionType.SINGLE_VALUE_OPTION]


class ListValueOptionModel(BaseModel):
    """Constraints on a list and its individual elements.

    `minimum_elements` and `maximum_elements` bound the number of items.
    `minimum_length` and `maximum_length` apply to individual strings.
    """

    name: str
    description: str
    required: bool
    default_value: list[Primitive] | None
    allow_duplicates: bool
    value_type: Literal["str", "int", "float", "bool"] | None
    minimum_length: int | None
    maximum_length: int | None
    greater_than: int | float | None
    less_than: int | float | None
    greater_than_or_equal_to: int | float | None
    less_than_or_equal_to: int | float | None
    minimum_elements: int | None
    maximum_elements: int | None
    validating_regex: str | None
    validating_function: str | None
    option_type: Literal[OptionType.LIST_VALUE_OPTION]


class ChoiceValueOptionModel(BaseModel):
    """Option that accepts one of the values in `available_values`."""

    name: str
    description: str
    required: bool
    default_value: Primitive | None
    available_values: list[Primitive]
    option_type: Literal[OptionType.CHOICE_VALUE_OPTION]


class ToggleableChoicesValueOptionModel(BaseModel):
    """Option that maps named choices to individual boolean settings."""

    name: str
    description: str
    required: bool
    default_value: dict[str, bool] | None
    available_values: list[str]
    option_type: Literal[OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION]


class DictionaryValueOptionModel(BaseModel):
    """String-keyed option with separate checks for keys, values and the whole mapping."""

    name: str
    description: str
    required: bool
    default_value: dict[str, Primitive] | None
    key_validating_regex: str | None
    key_validating_function: str | None
    value_type: Literal["str", "int", "float", "bool"] | None
    value_validating_regex: str | None
    value_validating_function: str | None
    validating_function: str | None
    option_type: Literal[OptionType.DICTIONARY_VALUE_OPTION]


# Discriminated union of all option models using the option_type field
OptionModel = Annotated[
    SingleValueOptionModel
    | ListValueOptionModel
    | ChoiceValueOptionModel
    | ToggleableChoicesValueOptionModel
    | DictionaryValueOptionModel,
    Field(discriminator="option_type"),
]
