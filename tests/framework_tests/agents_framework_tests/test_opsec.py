import pytest

from consortium.api.models.agent_capability_models import (
    AgentCapabilityModel,
    OpSecLevelModel,
)
from consortium.api.models.enums import OpSecLevel
from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    InvalidAgentCapabilityConfigurationParameterTypeError,
)


@pytest.mark.parametrize(
    ("preset", "expected_level"),
    [
        (OpSec.SILENT, OpSecLevel.SILENT),
        (OpSec.LOW, OpSecLevel.LOW),
        (OpSec.MODERATE, OpSecLevel.MODERATE),
        (OpSec.HIGH, OpSecLevel.HIGH),
        (OpSec.CRITICAL, OpSecLevel.CRITICAL),
    ],
)
def test_opsec_presets_seed_level_and_default_description(preset, expected_level):
    assert isinstance(preset, OpSec)
    assert preset.level is expected_level
    assert preset.description
    assert preset.reason is None

    serialized = preset.to_json()
    assert serialized == {
        "level": str(expected_level),
        "description": preset.description,
        "reason": None,
    }
    validated = OpSecLevelModel.model_validate(serialized)
    assert validated.level is expected_level
    assert validated.description == preset.description
    assert validated.reason is None


def test_calling_opsec_preset_attaches_reason_without_mutating_preset():
    with_reason = OpSec.HIGH(reason="Spawns a child shell process.")

    assert with_reason.level is OpSecLevel.HIGH
    assert with_reason.description == OpSec.HIGH.description
    assert with_reason.reason == "Spawns a child shell process."
    assert OpSec.HIGH.reason is None
    assert with_reason.to_json() == {
        "level": "HIGH",
        "description": OpSec.HIGH.description,
        "reason": "Spawns a child shell process.",
    }


def test_opsec_rejects_invalid_level_or_reason_types():
    with pytest.raises(TypeError):
        OpSec(level="HIGH")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        OpSec.LOW(reason=123)  # type: ignore[arg-type]


def test_capability_opsec_level_defaults_to_none_and_serializes():
    class _UnclassifiedCapability(BaseAgentCapability):
        name = "unclassified"

    class _ClassifiedCapability(BaseAgentCapability):
        name = "classified"
        opsec_level = OpSec.MODERATE(reason="Writes a file to disk.")

    unclassified_json = _UnclassifiedCapability.to_json()
    assert unclassified_json["opsec_level"] is None
    assert AgentCapabilityModel.model_validate(unclassified_json).opsec_level is None

    classified_json = _ClassifiedCapability.to_json()
    assert classified_json["opsec_level"] == {
        "level": "MODERATE",
        "description": OpSec.MODERATE.description,
        "reason": "Writes a file to disk.",
    }
    validated = AgentCapabilityModel.model_validate(classified_json)
    assert validated.opsec_level is not None
    assert validated.opsec_level.level is OpSecLevel.MODERATE
    assert validated.opsec_level.reason == "Writes a file to disk."


@pytest.mark.parametrize("bad_value", ["HIGH", OpSecLevel.HIGH, 3, {"level": "HIGH"}])
def test_capability_rejects_non_opsec_declaration(bad_value):
    with pytest.raises(InvalidAgentCapabilityConfigurationParameterTypeError):
        type(
            "_BadOpSecCapability",
            (BaseAgentCapability,),
            {"name": "bad_opsec", "opsec_level": bad_value},
        )
