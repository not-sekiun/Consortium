from pydantic import BaseModel

from consortium.api.models.enums import State
from consortium.api.models.error_models import ErrorModel


class StatusModel(BaseModel):
    """Current lifecycle state of a listener or agent generator.

    `error` describes a reported failure in `ERRORED` or an unexpected
    exception in `FATAL`. It is `None` in other states.
    """

    state: State
    error: ErrorModel | None
