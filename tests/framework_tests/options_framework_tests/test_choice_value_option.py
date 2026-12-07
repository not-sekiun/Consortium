import pytest

from consortium.framework._core.framework_exceptions.options_framework_exceptions import (
    OptionConfigurationError,
    OptionValueValidationError,
)
from consortium.framework.options import ChoiceValueOption


def test_init_with_empty_name():
    with pytest.raises(OptionConfigurationError):
        ChoiceValueOption(
            name="",
            description="This is a test option",
            available_values={"red", "green", "blue"},
        )


def test_init_with_empty_choices():
    with pytest.raises(OptionConfigurationError):
        ChoiceValueOption(
            name="test_option",
            description="This is a test option",
            available_values=set(),
        )


def test_init_with_valid_params():
    option = ChoiceValueOption(
        name="test_option",
        description="This is a test option",
        available_values={"red", "green", "blue"},
    )
    assert option.name == "test_option"
    assert option.description == "This is a test option"
    assert option.available_values == {"red", "green", "blue"}


def test_init_with_invalid_default_value():
    with pytest.raises(OptionConfigurationError):
        ChoiceValueOption(
            name="test_option",
            available_values={"red", "green", "blue"},
            default_value="invalid",
        )


@pytest.mark.parametrize("value", [[], {}])
def test_validate_unhashable_choice_raises_option_error(value):
    option = ChoiceValueOption(name="format", available_values={"exe", "dll"})

    with pytest.raises(OptionValueValidationError):
        option.validate_value(value)


def test_to_json():
    option = ChoiceValueOption(
        name="test_option",
        description="This is a test option",
        available_values={"red", "green", "blue"},
        default_value="red",
    )
    expected_json = {
        "name": "test_option",
        "description": "This is a test option",
        "required": True,
        "default_value": "red",
        "available_values": ["red", "green", "blue"],
        "option_type": "CHOICE_VALUE_OPTION",
    }
    option_json = option.to_json()

    # Sets don't preserve order when converted to lists, so we need to sort the
    # `available_value` array for both the expected and actual json.
    expected_json["available_values"].sort()
    option_json["available_values"].sort()

    assert expected_json == option_json
