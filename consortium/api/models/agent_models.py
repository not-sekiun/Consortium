from typing import Any, Literal

from pydantic import BaseModel

from consortium.api.models.agent_capability_models import AgentCapabilityModel
from consortium.api.models.enums import AgentStatus
from consortium.api.models.listener_and_agent_reference_models import (
    ListenerReferenceModel,
)

AgentSort = Literal[
    "datetime_first_checked_in",
    "-datetime_first_checked_in",
    "datetime_last_checked_in",
    "-datetime_last_checked_in",
    "name",
    "-name",
]
"""The order of a list of agents: a field, or `-field` for descending."""


class AgentModel(BaseModel):
    """Agent record at the time of the response.

    `capabilities` holds the full catalog of capabilities defined by the agent's
    type, keyed by name. `supported_capabilities` lists the subset of capability
    names loaded on this agent instance.
    `connected_listener` is `None` when the listener is no longer available.
    Host information fields can be `None` even for an active agent.
    """

    agent_id: str
    name: str
    description: str
    endpoint: str
    agent_type: str
    capabilities: dict[str, AgentCapabilityModel]
    supported_capabilities: list[str]
    user: str | None
    is_admin: bool | None
    os: str | None
    version: str | None
    arch: str | None
    pid: int | None
    locale: str | None
    remote_ip: str | None
    local_ip: str | None
    hostname: str | None
    datetime_first_checked_in: str
    datetime_last_checked_in: str
    status: AgentStatus
    connected_listener: ListenerReferenceModel | None
    agent_data: dict[str, Any] | None
