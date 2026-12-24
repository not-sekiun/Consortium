import json
import pathlib
from typing import Literal

# Writes fake extensions of the five kinds to disk: a directory with a `manifest.json`
# and the modules the loaders import. They do nothing but report the hooks that run to
# `extension_recorder`, so a test can make a hook fail, wait or load another extension.

Kind = Literal["plugin", "event-hook", "listener", "agent", "agent-handler"]

_PLUGIN = """\
from consortium.framework.plugins import BasePlugin
from tests.services_tests.mocks import extension_recorder as recorder


class Plugin(BasePlugin):
    label = {label!r}
    name = "Fake Plugin"
    description = "Fake plugin for the extensions service tests."
    version = {version!r}
    compatible_framework_version = ">=0.1.0a1"
    authors = {{"test"}}
    autostart = {autostart!r}
    extension_dependencies = {dependencies!r}

    async def on_setup(self):
        await recorder.run("setup", self.label)

    async def on_teardown(self):
        await recorder.run("teardown", self.label)

    async def on_started(self):
        await recorder.run("start", self.label)

    async def on_running(self):
        await self.stop_event.wait()

    async def on_stopped(self):
        await recorder.run("stop", self.label)

    async def on_cancelled(self):
        pass
"""

_EVENT_HOOK = """\
from consortium.framework.event_hooks import BaseEventHook, EventType
from tests.services_tests.mocks import extension_recorder as recorder


class EventHook(BaseEventHook):
    label = {label!r}
    name = "Fake Event Hook"
    description = "Fake event hook for the extensions service tests."
    version = {version!r}
    compatible_framework_version = ">=0.1.0a1"
    authors = {{"test"}}
    event_types = {{EventType.AGENT_REGISTERED}}
    extension_dependencies = {dependencies!r}

    async def on_setup(self):
        await recorder.run("setup", self.label)

    async def on_teardown(self):
        await recorder.run("teardown", self.label)

    async def on_triggered(self, event):
        await recorder.run("triggered", self.label)
"""

_LISTENER = {
    "listener.py": """\
from consortium.framework.listeners import BaseListener


class Listener(BaseListener):
    async def on_started(self) -> None:
        pass

    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def on_stopped(self) -> None:
        pass

    async def on_cancelled(self) -> None:
        pass
""",
    "listener_template.py": """\
from consortium.framework.listeners import BaseListenerTemplate

from .listener import Listener


class ListenerTemplate(BaseListenerTemplate):
    label = {label!r}
    name = "Fake Listener"
    description = "Fake listener for the extensions service tests."
    version = {version!r}
    compatible_framework_version = ">=0.1.0a1"
    authors = {{"test"}}
    listener = Listener
    listener_type = {type_name!r}
    extension_dependencies = {dependencies!r}
    options = set()

    def resolve_listener_endpoint(self, parameters):
        return "fake://localhost"
""",
}

_AGENT = {
    "agent_generator.py": """\
from consortium.framework.agents import BaseAgentGenerator


class AgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = []
""",
    "agent_template.py": """\
from consortium.framework.agents import BaseAgentTemplate

from .agent_generator import AgentGenerator


class AgentTemplate(BaseAgentTemplate):
    label = {label!r}
    name = "Fake Agent"
    description = "Fake agent for the extensions service tests."
    version = {version!r}
    compatible_framework_version = ">=0.1.0a1"
    authors = {{"test"}}
    agent_generator = AgentGenerator
    agent_type = {type_name!r}
    compatible_listener_types = set()
    extension_dependencies = {dependencies!r}
    options = set()
""",
}

_AGENT_HANDLER = """\
from consortium.framework.agents import BaseAgentCapability, BaseAgentHandler


class Ping(BaseAgentCapability):
    name = "ping"


class AgentHandler(BaseAgentHandler):
    label = {label!r}
    name = "Fake Agent Handler"
    description = "Fake agent handler for the extensions service tests."
    version = {version!r}
    compatible_framework_version = ">=0.1.0a1"
    authors = {{"test"}}
    agent_type = {type_name!r}
    capabilities = {{Ping}}
    extension_dependencies = {dependencies!r}
"""

_ENTRY_POINTS: dict[Kind, str] = {
    "plugin": "plugin:Plugin",
    "event-hook": "event_hook:EventHook",
    "listener": "listener_template:ListenerTemplate",
    "agent": "agent_template:AgentTemplate",
    "agent-handler": "agent_handler:AgentHandler",
}


def write_fake_extension(
    root: pathlib.Path,
    directory_name: str,
    kind: Kind,
    label: str,
    dependencies: set[str] | None = None,
    version: str = "0.1.0",
    autostart: bool = False,
    enabled: bool = True,
    declare_type: bool = True,
    agent_type: str | None = None,
) -> pathlib.Path:
    """Writes a fake extension to `root/directory_name` and returns its directory.

    Args:
        root: Where to write it, a directory that can be imported from.
        directory_name: The name of the extension's directory.
        kind: What kind of extension to write.
        label: Its label. Also names the listener type or agent type it declares.
        dependencies: Its `extension_dependencies`.
        version: Its version.
        autostart: Whether a plugin starts automatically.
        enabled: The `enabled` flag of the manifest.
        declare_type: Whether the manifest declares the `type`.
        agent_type: The agent type an agent names or an agent handler owns, instead of
            one named after its label. An agent only loads if one of its `dependencies`
            is a handler that owns its agent type.
    """
    directory = root / directory_name
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text("", encoding="utf-8")
    fields = {
        "label": label,
        "version": version,
        "dependencies": dependencies or set(),
        "autostart": autostart,
        "type_name": agent_type or f"type_of_{label}",
    }
    if kind == "plugin":
        files = {"plugin.py": _PLUGIN}
    elif kind == "event-hook":
        files = {"event_hook.py": _EVENT_HOOK}
    elif kind == "listener":
        files = _LISTENER
    elif kind == "agent-handler":
        files = {"agent_handler.py": _AGENT_HANDLER}
    else:
        files = _AGENT
    for file_name, source in files.items():
        (directory / file_name).write_text(source.format(**fields), encoding="utf-8")
    manifest = {"entry_point": _ENTRY_POINTS[kind], "enabled": enabled}
    if declare_type:
        manifest["type"] = kind
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory
