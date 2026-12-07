import pytest

from consortium.framework._core.framework_exceptions.options_framework_exceptions import (
    OptionConfigurationError,
    OptionValueValidationError,
)
from consortium.framework.options import DictionaryValueOption


def test_init_with_empty_name():
    with pytest.raises(OptionConfigurationError):
        DictionaryValueOption(
            name="",
            description="This is a test option",
            value_type=int,
            key_validating_regex=r"^[a-z]+$",
        )


def test_init_with_valid_params():
    option = DictionaryValueOption(
        name="test_option",
        description="This is a test option",
        value_type=int,
        key_validating_regex=r"^[a-z]+$",
    )
    assert option.name == "test_option"
    assert option.description == "This is a test option"
    assert option.value_type is int
    assert option.key_validating_regex == r"^[a-z]+$"


def test_init_with_invalid_value_type():
    with pytest.raises(OptionConfigurationError):
        DictionaryValueOption(name="test_option", value_type=list)


def test_init_with_invalid_default_value():
    with pytest.raises(OptionConfigurationError):
        DictionaryValueOption(
            name="test_option",
            value_type=int,
            default_value={"key": "invalid"},
        )


def test_validate_heterogeneous_scalar_values_without_value_type():
    option = DictionaryValueOption(name="settings")

    option.validate_value({"name": "worker", "count": 2, "ratio": 0.5, "enabled": True})


@pytest.mark.parametrize("invalid_value", [[], {"nested": []}, None, object()])
def test_validate_rejects_non_scalar_values_without_value_type(invalid_value):
    option = DictionaryValueOption(name="settings")

    with pytest.raises(OptionValueValidationError):
        option.validate_value({"mode": invalid_value})


def test_to_json():
    def test_function(_value):
        """
        This is a multiline
        test docstring that
        should be formatted
        into a single line.
        """

    option = DictionaryValueOption(
        name="test_option",
        description="This is a test option",
        value_type=int,
        key_validating_regex=r"^[a-z]+$",
        key_validating_function=test_function,
        value_validating_regex=r"^\d+$",
        value_validating_function=test_function,
        validating_function=test_function,
    )
    expected_json = {
        "name": "test_option",
        "description": "This is a test option",
        "required": True,
        "default_value": None,
        "key_validating_regex": r"^[a-z]+$",
        "key_validating_function": (
            "This is a multiline test docstring that should be formatted into a single "
            "line."
        ),
        "value_type": "int",
        "value_validating_regex": r"^\d+$",
        "value_validating_function": (
            "This is a multiline test docstring that should be formatted into a single "
            "line."
        ),
        "validating_function": (
            "This is a multiline test docstring that should be formatted into a single "
            "line."
        ),
        "option_type": "DICTIONARY_VALUE_OPTION",
    }
    assert option.to_json() == expected_json
