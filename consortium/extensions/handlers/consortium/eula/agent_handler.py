from consortium.framework.agents import BaseAgentHandler

from .agent_capabilities.cat import CatCapability
from .agent_capabilities.cd import CdCapability
from .agent_capabilities.cp import CpCapability
from .agent_capabilities.delay import DelayCapability
from .agent_capabilities.disconnect import DisconnectCapability
from .agent_capabilities.download import DownloadCapability
from .agent_capabilities.find import FindCapability
from .agent_capabilities.grep import GrepCapability
from .agent_capabilities.head import HeadCapability
from .agent_capabilities.kill import KillCapability
from .agent_capabilities.ls import LsCapability
from .agent_capabilities.mv import MvCapability
from .agent_capabilities.open import OpenCapability
from .agent_capabilities.ping import PingCapability
from .agent_capabilities.pkill import PkillCapability
from .agent_capabilities.ps import PsCapability
from .agent_capabilities.pwd import PwdCapability
from .agent_capabilities.rm import RmCapability
from .agent_capabilities.shell import ShellCapability
from .agent_capabilities.sleep import SleepCapability
from .agent_capabilities.tail import TailCapability
from .agent_capabilities.upload import UploadCapability


class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.eula"
    name = "Consortium Eula Agent Handler"
    description = (
        "The canonical Consortium agent handler for Eula agents, providing the "
        "shared capabilities for Eula implementations."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    agent_type = "eula_multi"
    capabilities = {
        DisconnectCapability,
        KillCapability,
        DelayCapability,
        SleepCapability,
        PingCapability,
        ShellCapability,
        DownloadCapability,
        UploadCapability,
        OpenCapability,
        CdCapability,
        CatCapability,
        HeadCapability,
        TailCapability,
        FindCapability,
        GrepCapability,
        PwdCapability,
        LsCapability,
        CpCapability,
        RmCapability,
        MvCapability,
        PsCapability,
        PkillCapability,
    }
