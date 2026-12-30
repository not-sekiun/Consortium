import asyncio
import contextlib
import signal
from abc import ABC, abstractmethod
from argparse import Namespace
from collections.abc import Generator, Iterable

from prompt_toolkit import HTML

import consortium.client.client_singletons as client_singletons
from consortium.api._lifecycle import complete_cleanup
from consortium.api.events import EventHandler
from consortium.api.exceptions import (
    ConsortiumAPIError,
    RestAPIConnectionError,
    RestAPIError,
    RestAPIOperationError,
    WebsocketsAPIConnectionError,
    WebsocketsEventsAccessRevokedError,
    WebsocketsEventsConnectionLostError,
    WebsocketsEventsReceiverError,
)
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.event_models import EventMessageModel
from consortium.client.client_session import ClientSession
from consortium.client.commands.resource_management_commands import (
    RESOURCE_MANAGEMENT_COMMANDS,
)
from consortium.client.exceptions.base_client_exception import BaseClientError
from consortium.client.exceptions.client_interpreter_exceptions import (
    UnclosedQuotesError,
)
from consortium.client.models.context_models import (
    AnyContext,
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    ExitClientSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutionValue,
)
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.command_registry import (
    CommandRegistry,
    CommandSpec,
)
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.repl_interface.parser import ParsedCommand
from consortium.client.repl_interface.prompt_reader import PromptMessage, PromptReader
from consortium.client.ui.messages import (
    print_error,
    print_error_detail,
    print_info,
    print_success,
    print_warning,
)
from consortium.client.utils.lifecycle_utils import run_cleanup_steps

_client_sessions_service = client_singletons.client_sessions_service


# Makes Ctrl+C end only the command that runs in `scope`, a timeout without a limit.
# `asyncio.run` would cancel the main task instead, which ends the client.
@contextlib.contextmanager
def _ctrl_c_ends(scope: asyncio.Timeout) -> Generator[None]:
    loop = asyncio.get_running_loop()

    def end_command(signal_number: int, frame: object) -> None:
        if not scope.expired():
            scope.reschedule(loop.time())
        # Wakes the loop, which may be waiting for something else.
        loop.call_soon_threadsafe(lambda: None)

    previous_handler = signal.signal(signal.SIGINT, end_command)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous_handler)


class _BaseInterpreter(ABC):
    def __init__(
        self,
        prompt: PromptMessage,
        commands: Iterable[CommandSpec],
        repl_state: ReplState,
    ):
        self.repl_state = repl_state
        self.command_registry = CommandRegistry(commands)
        self.completer = CustomCompleter(
            completions=self.command_registry.get_autocompletes_root,
            resolver=self.resolve_autocomplete,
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

    def register_command(self, command: CommandSpec) -> None:
        self.command_registry.register(command)

    def unregister_command(self, name: str) -> None:
        self.command_registry.unregister(name)

    # Callback rather than static HTML so prompt state changes (like renames) show up.
    @abstractmethod
    def _get_bottom_toolbar(self) -> HTML: ...

    @abstractmethod
    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> AnyContext: ...

    async def resolve_autocomplete(
        self, sentinel: Autocomplete
    ) -> AutocompleteResolutionValue:
        match sentinel:
            case Autocomplete.COMMANDS:
                return tuple(self.command_registry.commands)
            case Autocomplete.CLIENT_SESSION_ID:
                return tuple(
                    str(client_session.client_session_id)
                    for client_session in _client_sessions_service.get_all()
                )
            case Autocomplete.SERVER_NAME:
                return tuple(_client_sessions_service.servers)
            case _:
                return ()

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

    async def _loop(self) -> None:
        await self.on_loop()

    async def _exit(self) -> None:
        await self.on_exit()

    async def _handle_error(
        self, exc: Exception, *, during_enter: bool = False
    ) -> InterpreterSignal | None:
        return None

    async def _prompt_and_dispatch(self) -> InterpreterSignal:
        await self._loop()

        # The reader takes the next line of a resource file, if one is queued, before it
        # asks for any typing.
        self.repl_state.run_from_resource_file = bool(self.repl_state.resource_commands)
        try:
            input_string = await self.prompt_reader.read_complete_input()
        except EOFError:
            print_info("Exiting...")
            return ExitClientSignal()
        if not input_string.strip():
            return ContinueSignal()

        # The input itself is complete, but an alias from a file may not be.
        try:
            parsed_command = self.command_registry.parse_input_string(
                input_string, self.repl_state.aliases
            )
        except UnclosedQuotesError as exc:
            print_error("Failed to expand an alias.", exc=exc)
            return ContinueSignal()
        # Such as a missing directory or a full disk, which end only the command. A
        # `TimeoutError` is an `OSError` too.
        scope = asyncio.timeout(None)
        try:
            async with scope:
                with _ctrl_c_ends(scope):
                    interpreter_signal = await self.command_registry.dispatch(
                        parsed_command, self._build_command_context
                    )
        except OSError as exc:
            if scope.expired():
                print_info(f"Command '{parsed_command.command}' interrupted.")
                return ContinueSignal()
            print_error(f"Command '{parsed_command.command}' failed.", exc=exc)
            return ContinueSignal()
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


# For the lists shown on entering an interpreter: one that the user may not see is left
# out, and the interpreter is entered all the same.
@contextlib.contextmanager
def skip_list_without_permission(listed: str) -> Generator[None]:
    try:
        yield
    except RestAPIOperationError as exc:
        if exc.status_code != 403:
            raise
        print_warning(f"You do not have permission to list {listed}.")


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
        # A permission change updates the subscriptions while the interpreter may enter
        # or exit.
        self._subscriptions_lock = asyncio.Lock()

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

    def _get_bottom_toolbar(self) -> HTML:
        # format() escapes values, so names containing markup cannot break the HTML.
        return HTML(
            "<b><ansigreen> CONNECTED </ansigreen></b><b> {username}@{host}:{port} | "
            "'{name}': {client_session_id}</b>",
        ).format(
            username=self.client_session.username,
            host=self.client_session.remote_host,
            port=self.client_session.remote_port,
            name=self.client_session.name,
            client_session_id=self.client_session.client_session_id,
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

    async def resolve_autocomplete(
        self, sentinel: Autocomplete
    ) -> AutocompleteResolutionValue:
        if self.client_session.completion_store.manages(sentinel):
            return await self.client_session.completion_store.get(sentinel)
        return await super().resolve_autocomplete(sentinel)

    async def _agent_registered_event_handler(self, event: EventMessageModel) -> None:
        # The event's data is the registered agent.
        agent = AgentModel.model_validate(event.data)
        print_success(f"New agent '{agent.name}' ({agent.agent_id}) checked in")

    async def _run_completed_event_handler(self, event: EventMessageModel) -> None:
        print_success(event.message)

    async def _run_failed_event_handler(self, event: EventMessageModel) -> None:
        print_error(event.message)

    # Only what happens by itself: every other listener and generator event follows a
    # request, whose sender already sees the result.
    def get_event_handlers(self) -> dict[str, EventHandler]:
        return {
            "AGENT_REGISTERED": self._agent_registered_event_handler,
            "USER_UPDATED": self._user_updated_event_handler,
            "LISTENER_COMPLETED": self._run_completed_event_handler,
            "LISTENER_RUNTIME_ERRORED": self._run_failed_event_handler,
            "LISTENER_FATAL": self._run_failed_event_handler,
            "AGENT_GENERATOR_COMPLETED": self._run_completed_event_handler,
            "AGENT_GENERATOR_RUNTIME_ERRORED": self._run_failed_event_handler,
            "AGENT_GENERATOR_FATAL": self._run_failed_event_handler,
        }

    async def _enter(self) -> None:
        event_handlers = self.get_event_handlers()
        websockets_api = self.client_session.websockets_api
        # What a closed connection means is up to the session, which watches it.
        with contextlib.suppress(WebsocketsEventsAccessRevokedError):
            async with self._subscriptions_lock:
                if websockets_api.connected:
                    self._event_handlers = (
                        await websockets_api.subscribe_to_permitted_events(
                            event_handlers
                        )
                    )
        await super()._enter()

    async def _user_updated_event_handler(self, _event: EventMessageModel) -> None:
        async with self._subscriptions_lock:
            subscribed = self._event_handlers
            # The interpreter exited while this waited.
            if not subscribed:
                return
            websockets_api = self.client_session.websockets_api
            self._event_handlers = await websockets_api.update_permitted_subscriptions(
                event_handlers=self.get_event_handlers(), subscribed=subscribed
            )
            self.on_subscriptions_updated(previous=subscribed)

    def on_subscriptions_updated(self, previous: dict[str, EventHandler]) -> None:
        return None

    # Reverse of _enter, so on_exit still sees live subscriptions.
    async def _exit(self) -> None:
        await run_cleanup_steps(
            super()._exit,
            self._unsubscribe_event_handlers,
        )

    async def _unsubscribe_event_handlers(self) -> None:
        websockets_api = self.client_session.websockets_api
        with contextlib.suppress(WebsocketsEventsAccessRevokedError):
            async with self._subscriptions_lock:
                handlers, self._event_handlers = self._event_handlers, {}
                if handlers and websockets_api.connected:
                    await websockets_api.unsubscribe_from_events(handlers)

    async def _remove_failed_session(self) -> None:
        try:
            await _client_sessions_service.delete(
                client_session_id=self.client_session.client_session_id
            )
        except (BaseClientError, ConsortiumAPIError) as exc:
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
            self.client_session.wait_until_disconnected()
        )
        try:
            done, _ = await asyncio.wait(
                (repl_task, websocket_watcher), return_when=asyncio.FIRST_COMPLETED
            )
            if websocket_watcher in done:
                await websocket_watcher
            return await repl_task
        except (WebsocketsAPIConnectionError, WebsocketsEventsReceiverError) as exc:
            repl_task.cancel()
            await asyncio.gather(repl_task, return_exceptions=True)
            if isinstance(exc, WebsocketsEventsAccessRevokedError):
                print_error(
                    "Current session access was remotely revoked. Removing current "
                    "session and returning to disconnected interpreter..."
                )
            elif isinstance(exc, WebsocketsEventsConnectionLostError):
                print_error(
                    "Connection to server lost. Removing current session and "
                    "returning to disconnected interpreter..."
                )
            else:
                print_error(
                    f"{exc} Removing current session and returning to disconnected "
                    "interpreter..."
                )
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
            "<b><ansired> DISCONNECTED </ansired></b><b> Use the 'session connect' "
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
