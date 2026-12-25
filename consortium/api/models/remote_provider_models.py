from datetime import datetime

from pydantic import UUID4, BaseModel, Field

from consortium.api.models.agent_template_models import (
    LiveAgentTemplateReferenceModel,
)
from consortium.api.models.listener_template_models import (
    ListenerTemplateReferenceModel,
)


class RemoteProviderSummaryModel(BaseModel):
    """A connected remote provider as it appears in a list of them.

    `RemoteProviderModel` has the rest, and explains the fields.
    """

    provider_id: UUID4 = Field(examples=["string"])
    provider_name: str
    remote_address: str
    datetime_last_seen: datetime = Field(examples=["string"])


class RemoteProviderModel(BaseModel):
    """A remote provider that is connected to the server.

    A provider gets a new `provider_id` each time it connects.
    `datetime_last_seen` is when it last sent anything, a heartbeat included.
    """

    provider_id: UUID4 = Field(examples=["string"])
    provider_name: str
    protocol_version: str
    remote_address: str
    datetime_connected: datetime = Field(examples=["string"])
    datetime_last_seen: datetime = Field(examples=["string"])
    registered_agent_templates: list[LiveAgentTemplateReferenceModel]
    registered_listener_templates: list[ListenerTemplateReferenceModel]
