import asyncio
from abc import ABC, abstractmethod
from argparse import Namespace
from collections.abc import Iterable

from prompt_toolkit import HTML

import consortium.client.client_singletons as client_singletons
from consortium.client.client_session import ClientSession
from consortium.client.client_websockets_events_api import EventHandler
from consortium.client.commands.resource_management_commands import (
    RESOURCE_MANAGEMENT_COMMANDS,
)
from consortium.client.exceptions.base_client_exception import BaseClientError
from consortium.client.exceptions.rest_api_exceptions import (
    RestAPIConnectionError,
    RestAPIError,
    RestAPIOperationError,
)
from consortium.client.exceptions.websockets_api_exceptions import (
    WebsocketsAPIConnectionError,
)
from consortium.client.models.context_models import (
    AnyContext,
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutions,
)
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.command_registry import (
    CommandRegistry,
    CommandSpec,
)
from consortium.client.repl_interface.completion_store import (
    CompletionCollection,
    get_collections_for_autocompletes,
)
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.repl_interface.parser import ParsedCommand
from consortium.client.repl_interface.prompt_reader import PromptMessage, PromptReader
from consortium.client.utils.lifecycle_utils import complete_cleanup, run_cleanup_steps
from consortium.client.utils.printer_utils import (
    print_error,
    print_error_detail,
    print_info,
)

_client_sessions_service = client_singletons.client_sessions_service


class _BaseInterpreter(ABC):
    def __init__(
        self,
        prompt: PromptMessage,
        commands: Iterable[CommandSpec],
        repl_state: ReplState,
    ):
        self.repl_state = repl_state
        self.command_registry = CommandRegistry(commands)
        self._last_client_session_ids: tuple[str, ...] | None = None
        self.completer = CustomCompleter(
            completions_dict=self.command_registry.build_completions_dict(),
        )
        self.prompt_reader = PromptReader(
            prompt=prompt,
            completer=self.completer,
            toolbar_callback=self._get_bottom_toolbar,
            resource_commands=self.repl_state.resource_commands,
            history=self.repl_state.history,
        )

    @property
    def commands(self) -> dict[str, BaseCommand]:
        return self.command_registry.commands

    def register_command(self, command: CommandSpec, *, refresh: bool = True) -> None:
        self.command_registry.register(command)
        if refresh:
            self.refresh_autocomplete()

    def unregister_command(self, name: str, *, refresh: bool = True) -> None:
        self.command_registry.unregister(name)
        if refresh:
            self.refresh_autocomplete()

    # Callback rather than static HTML so prompt state changes (like renames) show up.
    @abstractmethod
    def _get_bottom_toolbar(self) -> HTML: ...

    @abstractmethod
    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> AnyContext: ...

    def _get_client_session_ids(self) -> tuple[str, ...]:
        return tuple(
            str(client_session.client_session_id)
            for client_session in _client_sessions_service.get_all_client_sessions()
        )

    # Subclasses extend this via super(). Session IDs live here because the core
    # session command registered on every interpreter declares them.
    def get_autocomplete_resolutions(self) -> AutocompleteResolutions:
        return {
            Autocomplete.CLIENT_SESSION_ID: list(self._get_client_session_ids()),
        }

    def refresh_autocomplete(self) -> None:
        resolutions = self.get_autocomplete_resolutions()
        self._last_client_session_ids = tuple(
            resolutions.get(Autocomplete.CLIENT_SESSION_ID, ())
        )
        self.completer.set_completions_dict(
            self.command_registry.build_completions_dict(resolutions=resolutions),
        )

    async def on_loop(self) -> None:
        return None

    async def on_enter(self) -> None:
        return None

    async def on_exit(self) -> None:
        return None

    # Internal lifecycle wrappers let base families add setup/teardown around subclass
    # hooks without requiring every interpreter to remember to call super().
    async def _enter(self) -> None:
        await self.on_enter()
        self.refresh_autocomplete()

    async def _loop(self) -> None:
        # Sessions can change from anywhere, so rebuild when session IDs drift.
        if self._get_client_session_ids() != self._last_client_session_ids:
            self.refresh_autocomplete()
        await self.on_loop()

    async def _exit(self) -> None:
        await self.on_exit()

    async def _handle_error(
        self, exc: Exception, *, during_enter: bool = False
    ) -> InterpreterSignal | None:
        return None

    async def _prompt_and_dispatch(self) -> InterpreterSignal:
        await self._loop()

        input_string = await self.prompt_reader.read_complete_input()
        if not input_string:
            return ContinueSignal()

        parsed_command = self.command_registry.parse_input_string(
            input_string, self.repl_state.aliases
        )
        interpreter_signal = await self.command_registry.dispatch(
            parsed_command, self._build_command_context
        )
        if not isinstance(interpreter_signal, InterpreterSignal):
            raise AssertionError(
                "Unsupported interpreter signal returned from command. "
                f"Received signal '{interpreter_signal}'",
            )
        return interpreter_signal

    async def _run_repl_loop(self) -> InterpreterSignal:
        try:
            await self._enter()
        except Exception as exc:
            signal = await self._handle_error(exc, during_enter=True)
            if signal is not None:
                return signal
            raise

        while True:
            try:
                signal = await self._prompt_and_dispatch()
            except KeyboardInterrupt:
                print_error(
                    "Keyboard interrupt ignored. Use 'exit' to exit the interpreter.",
                )
                continue
            except Exception as exc:
                signal = await self._handle_error(exc)
                if signal is None:
                    raise

            if not isinstance(signal, ContinueSignal):
                return signal

    # Unhandled errors propagate unreported: the client entrypoint reports them once.
    async def run(self) -> InterpreterSignal:
        try:
            return await self._run_repl_loop()
        finally:
            try:
                await complete_cleanup(self._exit())
            except Exception as exc:
                errors = exc.exceptions if isinstance(exc, ExceptionGroup) else (exc,)
                for error in errors:
                    print_error("Failed to clean up interpreter.", exc=error)


# Every connected interpreter registers repository resource commands here so no
# connected interpreter can omit server-wide resource management.
class BaseConnectedInterpreter(_BaseInterpreter):
    def __init__(
        self,
        prompt: PromptMessage,
        commands: Iterable[CommandSpec],
        client_session: ClientSession,
        repl_state: ReplState,
    ):
        self.client_session = client_session
        self._event_handlers: dict[str, EventHandler] = {}
        self._completion_collections: tuple[CompletionCollection, ...] | None = None

        commands_list = list(commands)
        registered_command_names = {command.name for command in commands_list}
        super().__init__(
            prompt=prompt,
            commands=[
                *commands_list,
                *(
                    command
                    for command in RESOURCE_MANAGEMENT_COMMANDS
                    if command.name not in registered_command_names
                ),
            ],
            repl_state=repl_state,
        )

    def register_command(self, command: CommandSpec, *, refresh: bool = True) -> None:
        self._completion_collections = None
        super().register_command(command, refresh=refresh)

    def unregister_command(self, name: str, *, refresh: bool = True) -> None:
        self._completion_collections = None
        super().unregister_command(name, refresh=refresh)

    # Inferred from registered commands and cached until commands change.
    @property
    def completion_collections(self) -> tuple[CompletionCollection, ...]:
        if self._completion_collections is None:
            self._completion_collections = get_collections_for_autocompletes(
                self.command_registry.get_autocompletes()
            )
        return self._completion_collections

    def _get_bottom_toolbar(self) -> HTML:
        # format() escapes values, so names containing markup cannot break the HTML.
        return HTML(
            "<b><ansigreen> CONNECTED </ansigreen></b><b> Current client session: "
            "{session} | Server: {host}:{port} | Logged in as: {username}</b>",
        ).format(
            session=self.client_session,
            host=self.client_session.remote_host,
            port=self.client_session.remote_port,
            username=self.client_session.username,
        )

    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> ConnectedContext:
        return ConnectedContext(
            command=parsed_command.command,
            arguments=parsed_command.arguments,
            parsed_args=parsed_args,
            raw_input=parsed_command.raw_input,
            client_session=self.client_session,
            repl_state=self.repl_state,
        )

    def get_autocomplete_resolutions(self) -> AutocompleteResolutions:
        return (
            super().get_autocomplete_resolutions()
            | self.client_session.completion_store.get_resolutions(
                self.completion_collections
            )
        )

    def _completion_data_changed(self, collection: CompletionCollection) -> None:
        if collection in self.completion_collections:
            self.refresh_autocomplete()

    def get_event_handlers(self) -> dict[str, EventHandler]:
        return {}

    async def _enter(self) -> None:
        self.client_session.completion_store.add_change_listener(
            self._completion_data_changed
        )
        event_handlers = self.get_event_handlers()
        if event_handlers:
            await self.client_session.websockets_api.subscribe_to_events(event_handlers)
            self._event_handlers = event_handlers
        await super()._enter()

    # Reverse of _enter, so on_exit still sees live subscriptions and completions.
    async def _exit(self) -> None:
        await run_cleanup_steps(
            super()._exit,
            self._unsubscribe_event_handlers,
            self._remove_completion_listener,
        )

    async def _remove_completion_listener(self) -> None:
        self.client_session.completion_store.remove_change_listener(
            self._completion_data_changed
        )

    async def _unsubscribe_event_handlers(self) -> None:
        handlers, self._event_handlers = self._event_handlers, {}
        websockets_api = self.client_session.websockets_api
        if handlers and websockets_api.connected:
            await websockets_api.unsubscribe_from_events(handlers)

    async def _remove_failed_session(self) -> None:
        try:
            await _client_sessions_service.remove_client_session_by_client_session_id(
                client_session_id=self.client_session.client_session_id
            )
        except BaseClientError as exc:
            print_error("Failed to log out remote session during cleanup.", exc=exc)

    async def _handle_error(
        self, exc: Exception, *, during_enter: bool = False
    ) -> InterpreterSignal | None:
        if isinstance(exc, RestAPIConnectionError):
            print_error(
                "Connection to server lost. Removing current session and returning "
                "to disconnected interpreter..."
            )
            await self._remove_failed_session()
            return ExitClientSessionSignal()

        if isinstance(exc, RestAPIError):
            print_error(str(exc))
            if isinstance(exc, RestAPIOperationError) and exc.detail:
                print_error_detail(exc.detail)
            # Session access revoked mid-session or JWT invalidated on restart.
            if isinstance(exc, RestAPIOperationError) and exc.status_code == 401:
                print_info(
                    "Current session access was remotely revoked. Removing current "
                    "session and returning to disconnected interpreter..."
                )
                await self._remove_failed_session()
                return ExitClientSessionSignal()
            return ExitClientSessionSignal() if during_enter else ContinueSignal()

        return None

    async def _run_repl_loop(self) -> InterpreterSignal:
        repl_task = asyncio.create_task(super()._run_repl_loop())
        websocket_watcher = asyncio.create_task(
            self.client_session.websockets_api.wait_for_failure()
        )
        try:
            done, _ = await asyncio.wait(
                (repl_task, websocket_watcher), return_when=asyncio.FIRST_COMPLETED
            )
            if websocket_watcher in done:
                await websocket_watcher
            return await repl_task
        except WebsocketsAPIConnectionError as exc:
            repl_task.cancel()
            await asyncio.gather(repl_task, return_exceptions=True)
            print_error(str(exc))
            await self._remove_failed_session()
            return ExitClientSessionSignal()
        finally:
            repl_task.cancel()
            websocket_watcher.cancel()
            await complete_cleanup(
                asyncio.gather(repl_task, websocket_watcher, return_exceptions=True)
            )


class BaseDisconnectedInterpreter(_BaseInterpreter):
    def _get_bottom_toolbar(self) -> HTML:
        return HTML(
            "<b><ansired> DISCONNECTED </ansired></b><b> Use the 'connect' "
            "command to connect to a server</b>"
        )

    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> DisconnectedContext:
        return DisconnectedContext(
            command=parsed_command.command,
            arguments=parsed_command.arguments,
            parsed_args=parsed_args,
            raw_input=parsed_command.raw_input,
            repl_state=self.repl_state,
        )
