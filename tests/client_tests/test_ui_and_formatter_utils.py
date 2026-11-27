import asyncio

import pytest
from pydantic import BaseModel, ValidationError, model_validator

import consortium.client.utils.formatter_utils as formatter_utils
from consortium.client.utils.ui_utils import with_spinner

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


async def test_with_spinner_defaults_to_no_timeout():
    @with_spinner(text="Working...")
    async def work() -> str:
        await asyncio.sleep(0.01)
        return "done"

    assert await work() == "done"


async def test_with_spinner_enforces_explicit_timeout():
    @with_spinner(text="Working...", timeout=0.05)
    async def slow_work() -> str:
        await asyncio.sleep(1)
        return "late"

    with pytest.raises(TimeoutError):
        await slow_work()


def test_format_validation_error_renders_nested_locations_and_model_errors():
    class Item(BaseModel):
        count: int

    class Payload(BaseModel):
        items: list[Item]

        @model_validator(mode="after")
        def _reject_empty(self):
            if not self.items:
                raise ValueError("items cannot be empty")
            return self

    with pytest.raises(ValidationError) as nested_exc:
        Payload(items=[{"count": "bad"}])
    nested_formatted = formatter_utils.format_validation_error(nested_exc.value)
    assert "1 validation error:" in nested_formatted
    assert "items[0].count:" in nested_formatted

    with pytest.raises(ValidationError) as model_exc:
        Payload(items=[])
    model_formatted = formatter_utils.format_validation_error(model_exc.value)
    assert "(model):" in model_formatted
    assert "items cannot be empty" in model_formatted
