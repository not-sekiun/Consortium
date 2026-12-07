import pytest

from consortium.framework._core.framework_exceptions.options_framework_exceptions import (
    OptionConfigurationError,
)
from consortium.framework.options import SingleValueOption


def test_init_with_empty_name():
    with pytest.raises(OptionConfigurationError):
        SingleValueOption(
            name="",
            description="This is a test option",
            value_type=int,
            validating_regex=r"^\d+$",
        )


def test_init_with_invalid_type():
    with pytest.raises(OptionConfigurationError):
        SingleValueOption(
            name="test_option",
            description="This is a test option",
            value_type=list,
            validating_regex=r"^\d+$",
        )


def test_init_with_valid_params():
    option = SingleValueOption(
        name="test_option",
        description="This is a test option",
        value_type=int,
        validating_regex=r"^\d+$",
    )
    assert option.name == "test_option"
    assert option.description == "This is a test option"
    assert option.value_type is int
    assert option.validating_regex == r"^\d+$"


def test_init_with_invalid_default_value():
    with pytest.raises(OptionConfigurationError):
        SingleValueOption(
            name="test_option",
            value_type=int,
            default_value="invalid",
        )


def test_to_json():
    def test_function(_value):
        """
        This is a multiline
        test docstring that
        should be formatted
        into a single line.
        """

    option = SingleValueOption(
        name="test_option",
        description="This is a test option",
        value_type=int,
        validating_regex=r"^\d+$",
        validating_function=test_function,
    )
    expected_json = {
        "name": "test_option",
        "description": "This is a test option",
        "required": True,
        "default_value": None,
        "value_type": "int",
        "minimum_length": None,
        "maximum_length": None,
        "less_than": None,
        "greater_than": None,
        "less_than_or_equal_to": None,
        "greater_than_or_equal_to": None,
        "validating_regex": r"^\d+$",
        "validating_function": (
            "This is a multiline test docstring that should be formatted into a single "
            "line."
        ),
        "option_type": "SINGLE_VALUE_OPTION",
    }
    assert option.to_json() == expected_json
