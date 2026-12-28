from consortium.client.commands.core_commands.agents import AgentsCommand
from consortium.client.commands.core_commands.alias import AliasCommand
from consortium.client.commands.core_commands.banner import BannerCommand
from consortium.client.commands.core_commands.channel import ChannelCommand
from consortium.client.commands.core_commands.clear import ClearCommand
from consortium.client.commands.core_commands.client_session import (
    ConnectedSessionCommand,
    DisconnectedSessionCommand,
)
from consortium.client.commands.core_commands.credential import CredentialCommand
from consortium.client.commands.core_commands.exec import ExecCommand
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.commands.core_commands.generators import GeneratorsCommand
from consortium.client.commands.core_commands.help import HelpCommand
from consortium.client.commands.core_commands.home import HomeCommand
from consortium.client.commands.core_commands.listeners import ListenersCommand
from consortium.client.commands.core_commands.rc import RcCommand
from consortium.client.commands.core_commands.remote_provider import (
    RemoteProviderCommand,
)
from consortium.client.commands.core_commands.role import RoleCommand
from consortium.client.commands.core_commands.server import ServerCommand
from consortium.client.commands.core_commands.user import UserCommand
from consortium.client.commands.core_commands.user_account import UserAccountCommand
from consortium.client.repl_interface.base_command import BaseCommand

UNIVERSAL_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    AliasCommand,
    ExitCommand,
    HelpCommand,
    ClearCommand,
    ExecCommand,
    BannerCommand,
    RcCommand,
)

CONNECTED_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    *UNIVERSAL_CORE_COMMANDS,
    AgentsCommand,
    GeneratorsCommand,
    ListenersCommand,
    HomeCommand,
    ConnectedSessionCommand,
    ServerCommand,
    RemoteProviderCommand,
    UserCommand,
    UserAccountCommand,
    RoleCommand,
    ChannelCommand,
    CredentialCommand,
)

DISCONNECTED_CORE_COMMANDS: tuple[type[BaseCommand], ...] = (
    *UNIVERSAL_CORE_COMMANDS,
    DisconnectedSessionCommand,
)
