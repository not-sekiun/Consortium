import json
import pathlib

from consortium.api.models.enums import EventType, State
from consortium.framework.plugins import BasePlugin
from consortium.server.utils import atomic_write_bytes

PERSISTENT_AGENT_GENERATORS_FILE_NAME = "persistent_agent_generators.json"
_AGENT_GENERATOR_ENTRY_KEYS = frozenset({"name", "description", "parameters"})


class Plugin(BasePlugin):
    label = "consortium.plugins.persistent_agent_generators_plugin"
    name = "Persistent Agent Generators Plugin"
    description = (
        "A plugin that tracks what agent generators are created right before the "
        "framework exits. Upon startup again, this plugin will automatically create "
        "those generators that were previously created."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    # The agent generators are restored when the server starts and saved when it
    # begins to stop, through the server's events. The plugin runs so that it shows as
    # running and can be stopped: while it is not running, it neither restores nor
    # saves.
    autostart = True

    @property
    def persistent_agent_generators_file(self) -> pathlib.Path:
        return self.root_directory / PERSISTENT_AGENT_GENERATORS_FILE_NAME

    async def on_setup(self) -> None:
        # Saving replaces the file, so it is done only once a restore has finished at
        # this server start. Otherwise a startup that fails or is cancelled before or
        # during the restore, or a file that could not be read, would be overwritten
        # with no, or only some, generators.
        self._restore_finished = False
        events_service = self.services.events_service
        events_service.register_event_handler_to_event_type(
            event_type=EventType.START_SERVER,
            event_handler=self.restore_agent_generators,
        )
        # The server emits this before it stops any agent generator.
        events_service.register_event_handler_to_event_type(
            event_type=EventType.STOP_SERVER, event_handler=self.save_agent_generators
        )

    async def on_teardown(self) -> None:
        events_service = self.services.events_service
        events_service.deregister_event_handler_from_event_type(
            event_type=EventType.START_SERVER,
            event_handler=self.restore_agent_generators,
        )
        events_service.deregister_event_handler_from_event_type(
            event_type=EventType.STOP_SERVER, event_handler=self.save_agent_generators
        )

    async def on_running(self) -> None:
        # The work happens in the event handlers, so wait here until stopped.
        await self.stop_event.wait()

    def _is_running(self) -> bool:
        # Starting returns before the run loop begins, so the plugin can still be
        # STARTED when the server emits an event right after loading it.
        return self.status.state in (State.STARTED, State.RUNNING)

    async def restore_agent_generators(self, event: object = None) -> None:
        """Creates the saved agent generators again.

        Every failure is logged rather than raised, so the server always starts.
        """
        if not self._is_running():
            self.event_logger.info(
                "The plugin is not running, so no agent generator was restored."
            )
            return
        try:
            saved_agent_generators = self._read_saved_agent_generators()
        except Exception as exc:
            self.event_logger.error(
                f"Failed to read the persistent agent generators file "
                f"{self.persistent_agent_generators_file}, so no agent generator was "
                f"restored and the file is left as it is for you to fix. "
                f"{type(exc).__name__}: {exc}"
            )
            return

        try:
            agent_templates = {
                agent_template.label: agent_template
                for agent_template in (
                    self.services.agent_templates_service.get_all_agent_templates()
                )
            }
        except Exception as exc:
            self.event_logger.error(
                f"Failed to get the agent templates, so no agent generator was "
                f"restored. {type(exc).__name__}: {exc}"
            )
            return
        for agent_template_label, agent_generators in saved_agent_generators.items():
            agent_template = agent_templates.get(agent_template_label)
            if agent_template is None:
                self.event_logger.warning(
                    f"No agent template has the label '{agent_template_label}', so "
                    f"its {len(agent_generators)} saved agent generator(s) were "
                    "skipped. The agent profile may have been relabelled or removed."
                )
                continue
            for agent_generator_data in agent_generators:
                try:
                    self._restore_agent_generator(agent_template, agent_generator_data)
                except Exception as exc:
                    self.event_logger.error(
                        f"Failed to restore an agent generator from agent template "
                        f"'{agent_template_label}'. {type(exc).__name__}: {exc}"
                    )
        self._restore_finished = True

    async def save_agent_generators(self, event: object = None) -> None:
        """Writes every agent generator to the persistent file.

        A failure is logged rather than raised, and leaves the file as it was.
        """
        if not self._is_running():
            self.event_logger.info(
                "The plugin is not running, so the agent generators are not saved. The "
                "file keeps what was saved before."
            )
            return
        if not self._restore_finished:
            self.event_logger.warning(
                f"The agent generators were not restored from "
                f"{self.persistent_agent_generators_file} at this server start, so "
                "they are not saved over it."
            )
            return
        saved_agent_generators: dict[str, list[dict]] = {}
        try:
            for (
                agent_generator
            ) in self.services.agent_generators_service.get_all_agent_generators():
                saved_agent_generators.setdefault(
                    str(agent_generator.creating_agent_template.label), []
                ).append(
                    {
                        "name": agent_generator.name,
                        "description": agent_generator.description,
                        "parameters": agent_generator.parameters,
                    }
                )
            atomic_write_bytes(
                self.persistent_agent_generators_file,
                json.dumps(saved_agent_generators, indent=4).encode(),
            )
        except Exception as exc:
            self.event_logger.error(
                f"Failed to save the agent generators to "
                f"{self.persistent_agent_generators_file}. "
                f"{type(exc).__name__}: {exc}"
            )
            return
        self.event_logger.success(
            f"Saved {sum(map(len, saved_agent_generators.values()))} agent "
            f"generator(s) to {self.persistent_agent_generators_file}"
        )

    def _read_saved_agent_generators(self) -> dict[str, list[dict]]:
        if not self.persistent_agent_generators_file.exists():
            self.event_logger.info(
                f"No persistent agent generators file at "
                f"{self.persistent_agent_generators_file}, so there are no agent "
                "generators to restore."
            )
            return {}
        content = self.persistent_agent_generators_file.read_text(
            encoding="utf-8"
        ).strip()
        if not content:
            self.event_logger.warning(
                "The persistent agent generators file is empty. Treating it as no "
                "agent generators."
            )
            return {}
        saved_agent_generators = json.loads(content)
        if not isinstance(saved_agent_generators, dict) or not all(
            isinstance(agent_generators, list)
            for agent_generators in saved_agent_generators.values()
        ):
            raise ValueError(
                "expected an object mapping agent template labels to lists"
            )
        return saved_agent_generators

    def _restore_agent_generator(
        self, agent_template, agent_generator_data: object
    ) -> None:
        # Checked before anything is created, so a bad entry leaves nothing behind.
        if not isinstance(agent_generator_data, dict):
            raise ValueError("expected an object for each saved agent generator")
        if missing_keys := _AGENT_GENERATOR_ENTRY_KEYS - agent_generator_data.keys():
            raise ValueError(
                f"the saved agent generator has no {', '.join(sorted(missing_keys))}"
            )
        agent_generator = self.services.agent_generators_service.create_agent_generator_from_agent_template_by_agent_template_id(
            agent_template_id=str(agent_template.agent_template_id),
            parameters=agent_generator_data["parameters"],
            name=agent_generator_data["name"],
            description=agent_generator_data["description"],
        )
        self.event_logger.success(f"Created agent generator '{agent_generator.name}'.")
