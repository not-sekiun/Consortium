from argparse import Namespace
from dataclasses import dataclass

from consortium.api.models.agent_models import AgentModel
from consortium.client.client_session import ClientSession
from consortium.client.models.repl_state_model import ReplState
from consortium.client.models.template_models import TemplateInUse


@dataclass(kw_only=True)
class _Context:
    command: str
    arguments: list[str]
    parsed_args: Namespace
    raw_input: str
    repl_state: ReplState


@dataclass(kw_only=True)
class ConnectedContext(_Context):
    client_session: ClientSession


@dataclass(kw_only=True)
class InteractAgentContext(ConnectedContext):
    agent: AgentModel


@dataclass(kw_only=True)
class UseAgentTemplateContext(ConnectedContext):
    agent_template: TemplateInUse


@dataclass(kw_only=True)
class UseListenerTemplateContext(ConnectedContext):
    listener_template: TemplateInUse


@dataclass(kw_only=True)
class DisconnectedContext(_Context): ...


type AnyContext = ConnectedContext | DisconnectedContext
