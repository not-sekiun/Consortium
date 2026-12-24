import json
import uuid

import pytest

from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import (
    RegistrationMessageModel,
    TaskOutputMessageModel,
)

pytestmark = pytest.mark.anyio

# `from_json` is where the JSON of an agent, which nobody can vouch for, becomes a message.

# Half of a surrogate pair, which JSON can escape. Python reports a Linux file name that is
# not UTF-8 like this, so an honest agent sends them too.
_NOT_ENCODABLE = "caf\udce9.txt"


def _as(form, message):
    if form == "object":
        return message
    text = json.dumps(message)
    return text if form == "text" else text.encode()


_FORMS = pytest.mark.parametrize("form", ["text", "bytes", "object"])


@_FORMS
async def test_text_that_cannot_be_encoded_is_replaced_and_the_result_arrives(form):
    output = TaskOutputMessageModel.from_json(
        _as(
            form,
            {
                "task_id": str(uuid.uuid4()),
                "success": True,
                "message": "\U0001f600",
                "data": {"entries": [{"name": _NOT_ENCODABLE}], _NOT_ENCODABLE: 1},
            },
        )
    )
    inbox = TaskMessagesQueue()

    await inbox.put(output)

    assert (await inbox.get()).data == {
        "entries": [{"name": "caf?.txt"}],
        "caf?.txt": 1,
    }
    assert output.message == "\U0001f600"


@_FORMS
def test_a_registration_can_always_be_encoded(form):
    registration = RegistrationMessageModel.from_json(
        _as(form, {"agent_type": "eula", "hostname": _NOT_ENCODABLE})
    )

    # Escaped, as the test runner cannot report a text that has no encoding either.
    assert ascii(registration.hostname) == "'caf?.txt'"


@pytest.mark.parametrize(
    "message",
    [
        b'{"agent_type": "eula", "agent_data": {"a": ' + b"[" * 200_000,
        b'{"agent_type": "eula", "agent_data": {"a": '
        + b"[" * 200_000
        + b"]" * 200_000
        + b"}}",
        b"\xff\xfe\xfd",
        b"",
        b"[]",
        {"agent_type": "eula", "agent_data": {"a": object()}},
    ],
    ids=["cut-off", "too-deep", "not-text", "empty", "not-an-object", "not-json"],
)
def test_what_is_not_a_message_is_a_value_error(message):
    with pytest.raises(ValueError):
        RegistrationMessageModel.from_json(message)
