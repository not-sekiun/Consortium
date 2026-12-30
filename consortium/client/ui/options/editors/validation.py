import math
import re
from dataclasses import dataclass

from consortium.api.models.option_models import (
    DictionaryValueOptionModel,
    ListValueOptionModel,
    Primitive,
    SingleValueOptionModel,
)
from consortium.client.ui.console import console

_TRUE_WORDS = {"true", "t", "1"}
_FALSE_WORDS = {"false", "f", "0"}


# What one typed value has to satisfy: an option's own value, an element of a list, or a
# key or value of a dictionary. The server checks the same again, along with what only it
# can run, which `server_check` describes.
@dataclass(frozen=True, slots=True)
class ValueRules:
    value_type: str | None
    minimum_length: int | None = None
    maximum_length: int | None = None
    greater_than: int | float | None = None
    less_than: int | float | None = None
    greater_than_or_equal_to: int | float | None = None
    less_than_or_equal_to: int | float | None = None
    validating_regex: str | None = None
    server_check: str | None = None


# The rules of a single value, or of each element of a list.
def value_rules(option: SingleValueOptionModel | ListValueOptionModel) -> ValueRules:
    return ValueRules(
        value_type=option.value_type,
        minimum_length=option.minimum_length,
        maximum_length=option.maximum_length,
        greater_than=option.greater_than,
        less_than=option.less_than,
        greater_than_or_equal_to=option.greater_than_or_equal_to,
        less_than_or_equal_to=option.less_than_or_equal_to,
        validating_regex=option.validating_regex,
        server_check=option.validating_function,
    )


def dictionary_key_rules(option: DictionaryValueOptionModel) -> ValueRules:
    return ValueRules(
        value_type="str",
        validating_regex=option.key_validating_regex,
        server_check=option.key_validating_function,
    )


def dictionary_value_rules(option: DictionaryValueOptionModel) -> ValueRules:
    return ValueRules(
        value_type=option.value_type,
        validating_regex=option.value_validating_regex,
        server_check=option.value_validating_function,
    )


# Raises a `ValueError` that tells the user what to type instead.
def parse_value(text: str, value_type: str) -> Primitive:
    match value_type:
        case "int":
            try:
                return int(text)
            except ValueError:
                raise ValueError("Enter a whole number") from None
        case "float":
            try:
                number = float(text)
            except ValueError:
                raise ValueError("Enter a number") from None
            if not math.isfinite(number):
                raise ValueError("Enter a finite number")
            return number
        case "bool":
            word = text.strip().casefold()
            if word in _TRUE_WORDS:
                return True
            if word in _FALSE_WORDS:
                return False
            raise ValueError("Enter true or false")
        case _:
            return text


# As the server does it: a whole number is as good a float as any other, and a boolean is
# not a number.
def _is_of_type(value: Primitive, value_type: str) -> bool:
    match value_type:
        case "str":
            return isinstance(value, str)
        case "bool":
            return isinstance(value, bool)
        case "int":
            return isinstance(value, int) and not isinstance(value, bool)
        case _:
            return isinstance(value, int | float) and not isinstance(value, bool)


# Raises a `ValueError` naming the first rule the value breaks.
def check_value(rules: ValueRules, value: Primitive) -> None:
    if rules.value_type is not None and not _is_of_type(
        value=value, value_type=rules.value_type
    ):
        raise ValueError(f"Must be of type {rules.value_type}")
    if isinstance(value, str):
        if rules.minimum_length is not None and len(value) < rules.minimum_length:
            raise ValueError(f"Must have at least {rules.minimum_length} characters")
        if rules.maximum_length is not None and len(value) > rules.maximum_length:
            raise ValueError(f"Must have at most {rules.maximum_length} characters")
    else:
        if rules.greater_than is not None and value <= rules.greater_than:
            raise ValueError(f"Must be greater than {rules.greater_than}")
        if rules.less_than is not None and value >= rules.less_than:
            raise ValueError(f"Must be less than {rules.less_than}")
        minimum = rules.greater_than_or_equal_to
        if minimum is not None and value < minimum:
            raise ValueError(f"Must be at least {minimum}")
        maximum = rules.less_than_or_equal_to
        if maximum is not None and value > maximum:
            raise ValueError(f"Must be at most {maximum}")
    # Matched from the start only, as the server does.
    if rules.validating_regex and not re.match(rules.validating_regex, str(value)):
        raise ValueError(f"Must match {rules.validating_regex}")


# The rules on one line, for before anything is wrong.
def describe_rules(rules: ValueRules) -> str:
    parts = []
    if rules.minimum_length is not None:
        parts.append(f"At least {rules.minimum_length} characters")
    if rules.maximum_length is not None:
        parts.append(f"At most {rules.maximum_length} characters")
    if rules.greater_than is not None:
        parts.append(f"Greater than {rules.greater_than}")
    if rules.greater_than_or_equal_to is not None:
        parts.append(f"At least {rules.greater_than_or_equal_to}")
    if rules.less_than is not None:
        parts.append(f"Less than {rules.less_than}")
    if rules.less_than_or_equal_to is not None:
        parts.append(f"At most {rules.less_than_or_equal_to}")
    if rules.validating_regex:
        parts.append(f"Matches {rules.validating_regex}")
    if rules.server_check:
        parts.append(f"Server checks: {rules.server_check}")
    return f" {console.symbols.separator} ".join(parts)
