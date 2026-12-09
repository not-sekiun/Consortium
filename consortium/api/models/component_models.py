from pydantic import BaseModel

from consortium.api.models.enums import State
from consortium.api.models.error_models import ErrorModel


class StatusModel(BaseModel):
    state: State
    error: ErrorModel | None
