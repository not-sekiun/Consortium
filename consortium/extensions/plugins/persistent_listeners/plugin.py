import json
import pathlib

from consortium.api.models.enums import EventType, State
from consortium.framework.plugins import BasePlugin
from consortium.server.utils import atomic_write_bytes

PERSISTENT_LISTENERS_FILE_NAME = "persistent_listeners.json"
_LISTENER_ENTRY_KEYS = frozenset(
    {"previously_running", "name", "description", "parameters"}
)


class Plugin(BasePlugin):
    label = "consortium.plugins.persistent_listeners_plugin"
    name = "Persistent Listeners Plugin"
    description = (
        "A plugin that tracks what listeners are created and running right before the "
        "framework exits. Upon startup again, this plugin will automatically create "
        "and run those listeners that were previously created and running again."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    # The listeners are restored when the server starts and saved when it begins to
    # stop, through the server's events. The plugin runs so that it shows as running and
    # can be stopped: while it is not running, it neither restores nor saves.
    autostart = True

    @property
    def persistent_listeners_file(self) -> pathlib.Path:
        return self.root_directory / PERSISTENT_LISTENERS_FILE_NAME

    async def on_setup(self) -> None:
        # Saving replaces the file, so it is done only once a restore has finished at
        # this server start. Otherwise a startup that fails or is cancelled before or
        # during the restore, or a file that could not be read, would be overwritten
        # with no, or only some, listeners.
        self._restore_finished = False
        events_service = self.services.events_service
        events_service.register_event_handler_to_event_type(
            event_type=EventType.START_SERVER, event_handler=self.restore_listeners
        )
        # The server emits this before it stops any listener, so whether each one is
        # running is still known.
        events_service.register_event_handler_to_event_type(
            event_type=EventType.STOP_SERVER, event_handler=self.save_listeners
        )

    async def on_teardown(self) -> None:
        events_service = self.services.events_service
        events_service.deregister_event_handler_from_event_type(
            event_type=EventType.START_SERVER, event_handler=self.restore_listeners
        )
        events_service.deregister_event_handler_from_event_type(
            event_type=EventType.STOP_SERVER, event_handler=self.save_listeners
        )

    async def on_running(self) -> None:
        # The work happens in the event handlers, so wait here until stopped.
        await self.stop_event.wait()

    def _is_running(self) -> bool:
        # Starting returns before the run loop begins, so the plugin can still be
        # STARTED when the server emits an event right after loading it.
        return self.status.state in (State.STARTED, State.RUNNING)

    async def restore_listeners(self, event: object = None) -> None:
        """Creates the saved listeners again, and starts those that were running.

        Every failure is logged rather than raised, so the server always starts.
        """
        if not self._is_running():
            self.event_logger.info(
                "The plugin is not running, so no listener was restored."
            )
            return
        try:
            saved_listeners = self._read_saved_listeners()
        except Exception as exc:
            self.event_logger.error(
                f"Failed to read the persistent listeners file "
                f"{self.persistent_listeners_file}, so no listener was restored and "
                f"the file is left as it is for you to fix. {type(exc).__name__}: {exc}"
            )
            return

        try:
            listener_templates = {
                listener_template.label: listener_template
                for listener_template in (
                    self.services.listener_templates_service.get_all_listener_templates()
                )
            }
        except Exception as exc:
            self.event_logger.error(
                f"Failed to get the listener templates, so no listener was restored. "
                f"{type(exc).__name__}: {exc}"
            )
            return
        for listener_template_label, listeners in saved_listeners.items():
            listener_template = listener_templates.get(listener_template_label)
            if listener_template is None:
                self.event_logger.warning(
                    f"No listener template has the label '{listener_template_label}', "
                    f"so its {len(listeners)} saved listener(s) were skipped. The "
                    "listener profile may have been relabelled or removed."
                )
                continue
            for listener_data in listeners:
                try:
                    await self._restore_listener(listener_template, listener_data)
                except Exception as exc:
                    self.event_logger.error(
                        f"Failed to restore a listener from listener template "
                        f"'{listener_template_label}'. {type(exc).__name__}: {exc}"
                    )
        self._restore_finished = True

    async def save_listeners(self, event: object = None) -> None:
        """Writes every listener, and whether it is running, to the persistent file.

        A failure is logged rather than raised, and leaves the file as it was.
        """
        if not self._is_running():
            self.event_logger.info(
                "The plugin is not running, so the listeners are not saved. The "
                "file keeps what was saved before."
            )
            return
        if not self._restore_finished:
            self.event_logger.warning(
                f"The listeners were not restored from {self.persistent_listeners_file} "
                "at this server start, so they are not saved over it."
            )
            return
        saved_listeners: dict[str, list[dict]] = {}
        try:
            for listener in self.services.listeners_service.get_all_listeners():
                saved_listeners.setdefault(
                    str(listener.creating_listener_template.label), []
                ).append(
                    {
                        "previously_running": listener.status.state == State.RUNNING,
                        "name": listener.name,
                        "description": listener.description,
                        "parameters": listener.parameters,
                    }
                )
            atomic_write_bytes(
                self.persistent_listeners_file,
                json.dumps(saved_listeners, indent=4).encode(),
            )
        except Exception as exc:
            self.event_logger.error(
                f"Failed to save the listeners to {self.persistent_listeners_file}. "
                f"{type(exc).__name__}: {exc}"
            )
            return
        self.event_logger.success(
            f"Saved {sum(map(len, saved_listeners.values()))} listener(s) to "
            f"{self.persistent_listeners_file}"
        )

    def _read_saved_listeners(self) -> dict[str, list[dict]]:
        if not self.persistent_listeners_file.exists():
            self.event_logger.info(
                f"No persistent listeners file at {self.persistent_listeners_file}, "
                "so there are no listeners to restore."
            )
            return {}
        content = self.persistent_listeners_file.read_text(encoding="utf-8").strip()
        if not content:
            self.event_logger.warning(
                "The persistent listeners file is empty. Treating it as no listeners."
            )
            return {}
        saved_listeners = json.loads(content)
        if not isinstance(saved_listeners, dict) or not all(
            isinstance(listeners, list) for listeners in saved_listeners.values()
        ):
            raise ValueError(
                "expected an object mapping listener template labels to lists"
            )
        return saved_listeners

    async def _restore_listener(self, listener_template, listener_data: object) -> None:
        # Checked before anything is created, so a bad entry leaves no listener behind.
        if not isinstance(listener_data, dict):
            raise ValueError("expected an object for each saved listener")
        if missing_keys := _LISTENER_ENTRY_KEYS - listener_data.keys():
            raise ValueError(
                f"the saved listener has no {', '.join(sorted(missing_keys))}"
            )
        if not isinstance(listener_data["previously_running"], bool):
            raise ValueError("previously_running must be true or false")
        listeners_service = self.services.listeners_service
        listener = listeners_service.create_listener_from_listener_template_by_listener_template_id(
            listener_template_id=str(listener_template.listener_template_id),
            parameters=listener_data["parameters"],
            name=listener_data["name"],
            description=listener_data["description"],
        )
        if not listener_data["previously_running"]:
            self.event_logger.success(f"Created listener '{listener.name}'.")
            return
        try:
            await listeners_service.start_listener_by_listener_id(
                listener_id=str(listener.listener_id),
            )
        except Exception as exc:
            # The listener stays created, so it can be started by hand.
            self.event_logger.error(
                f"Created listener '{listener.name}', but failed to start it. "
                f"{type(exc).__name__}: {exc}"
            )
            return
        self.event_logger.success(f"Created and started listener '{listener.name}'.")
