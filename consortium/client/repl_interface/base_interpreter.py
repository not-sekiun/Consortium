import asyncio
from argparse import Namespace

from aiohttp import ClientConnectionError
from prompt_toolkit import HTML
from rich.columns import Columns
from rich.panel import Panel
from rich.pretty import Pretty
from rich.text import Text
from websockets.exceptions import ConnectionClosed

import consortium.client.client_singletons as client_singletons
from consortium.client.client_session import ClientSession
from consortium.client.client_websockets_events_api import (
    EventHandler,
    WebsocketsEventsAPI,
)
from consortium.client.commands.resource_management_commands import (
    RESOURCE_MANAGEMENT_COMMANDS,
)
from consortium.client.completion_data import CompletionDataProvider, CompletionDataView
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
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutions,
)
from consortium.client.repl_interface.base_command import (
    BaseCommand,
)
from consortium.client.repl_interface.command_registry import CommandRegistry
from consortium.client.repl_interface.custom_completer import (
    CompletionsDict,
    CustomCompleter,
)
from consortium.client.repl_interface.parser import ParsedCommand
from consortium.client.repl_interface.prompt_reader import PromptMessage, PromptReader
from consortium.client.utils.lifecycle_utils import complete_cleanup
from consortium.client.utils.printer_utils import console, print_error, print_info

_client_sessions_service = client_singletons.client_sessions_service


class _BaseInterpreter[TClientSession: (ClientSession, None)]:
    def __init__(
        self,
        prompt: PromptMessage,
        commands: list[BaseCommand],
        client_session: TClientSession,
        interpreter_context: BaseInterpreterContext,
        *,
        prompt_reader: PromptReader | None = None,
    ):
        self.client_session = client_session
        self.interpreter_context = interpreter_context
        self.command_registry = CommandRegistry(commands)
        self.interpreter_context.commands_info = self.command_registry.commands_info
        self.completer = CustomCompleter(
            completions_dict=self.build_completions_dict(),
        )
        self.prompt_reader = (
            prompt_reader
            if prompt_reader is not None
            else PromptReader(
                prompt=prompt,
                completer=self.completer,
                toolbar_callback=self._get_bottom_toolbar_string,
                resource_commands=self.interpreter_context.resource_commands,
            )
        )

    @property
    def commands(self) -> dict[str, BaseCommand]:
        return self.command_registry.commands

    def register_command(self, command: BaseCommand, *, refresh: bool = True) -> None:
        self.command_registry.register(command)
        if refresh:
            self.refresh_autocomplete()

    def unregister_command(self, name: str, *, refresh: bool = True) -> None:
        self.command_registry.unregister(name)
        if refresh:
            self.refresh_autocomplete()

    # We provide a function because it needs to be called on every prompt update. The
    # name of the session can be renamed at any moment. Just passing in `HTML` object
    # to the `bottom_toolbar` parameter does not cause that `HTML` object to be updated
    # on every prompt.
    def _get_bottom_toolbar_string(self) -> HTML:
        if not self.client_session:
            return HTML(
                "<b><ansired> DISCONNECTED </ansired></b><b> Use the 'connect' "
                "command to connect to a server</b>"
            )
        return HTML(
            f"<b><ansigreen> CONNECTED </ansigreen></b><b> Current client session: "
            f"{self.client_session} | Server: "
            f"{self.client_session.remote_host}:{self.client_session.remote_port} | "
            f"Logged in as: {self.client_session.username}</b>",
        )

    async def _get_complete_input(self) -> str:
        return await self.prompt_reader.read_complete_input()

    def _parse_input_string(self, input_string: str) -> ParsedCommand:
        return self.command_registry.parse_input_string(
            input_string, self.interpreter_context.aliases
        )

    async def _dispatch_command(
        self, parsed_command: ParsedCommand
    ) -> InterpreterSignal:
        return await self.command_registry.dispatch(
            parsed_command, self._build_command_context
        )

    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> ConnectedContext | DisconnectedContext:
        return (
            ConnectedContext(
                command=parsed_command.command,
                arguments=parsed_command.arguments,
                parsed_args=parsed_args,
                raw_input=parsed_command.raw_input,
                client_session=self.client_session,
                interpreter_context=self.interpreter_context,
            )
            if self.client_session is not None
            else DisconnectedContext(
                command=parsed_command.command,
                arguments=parsed_command.arguments,
                parsed_args=parsed_args,
                raw_input=parsed_command.raw_input,
                interpreter_context=self.interpreter_context,
            )
        )

    def build_completions_dict(
        self,
        resolutions: AutocompleteResolutions | None = None,
    ) -> CompletionsDict:
        return self.command_registry.build_completions_dict(resolutions)

    # The values this interpreter's commands declare their autocompletes against.
    # Overridden by interpreters that hold runtime data, calling `super()` first when
    # they extend another interpreter's resolutions. The client session IDs are resolved
    # here rather than by the individual interpreters because the session command every
    # interpreter registers as a core command declares them.
    def get_autocomplete_resolutions(self) -> AutocompleteResolutions:
        return {
            Autocomplete.CLIENT_SESSION_ID: [
                str(client_session.client_session_id)
                for client_session in _client_sessions_service.get_all_client_sessions()
            ],
        }

    # Called by interpreters whenever the data behind their sentinels changes
    def refresh_autocomplete(self) -> None:
        self.completer.set_completions_dict(
            self.build_completions_dict(
                resolutions=self.get_autocomplete_resolutions(),
            ),
        )

    async def on_loop(self) -> None: ...

    async def on_enter(self) -> None: ...

    async def on_exit(self) -> None: ...

    # Wrappers around the `on_enter`, `on_loop` and `on_exit` hooks the interpreters
    # implement, so that setup, teardown and per prompt work shared by a whole family of
    # interpreters (see `BaseConnectedInterpreter`) can be run around them without every
    # interpreter having to remember to call `super()`.
    async def _enter(self) -> None:
        await self.on_enter()

    async def _loop(self) -> None:
        # Client sessions can be created and removed from anywhere in the client, so the
        # completions of the session command every interpreter registers as a core
        # command are rebuilt on every prompt rather than off the back of an event.
        self.refresh_autocomplete()
        await self.on_loop()

    async def _exit(self) -> None:
        await self.on_exit()

    async def run(self) -> InterpreterSignal:
        runner = None
        watcher = None
        try:
            events_api = getattr(self.client_session, "websockets_api", None)
            if isinstance(events_api, WebsocketsEventsAPI):
                runner = asyncio.create_task(self._run())
                watcher = asyncio.create_task(events_api.wait_for_failure())
                done, _ = await asyncio.wait(
                    (runner, watcher), return_when=asyncio.FIRST_COMPLETED
                )
                if watcher in done:
                    await watcher
                return await runner
            return await self._run()
        except WebsocketsAPIConnectionError as exc:
            if runner is not None:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            print_error(str(exc))
            await self._remove_failed_session()
            return ExitClientSessionSignal()
        finally:
            tasks = [task for task in (runner, watcher) if task is not None]
            for task in tasks:
                task.cancel()
            try:
                await complete_cleanup(asyncio.gather(*tasks, return_exceptions=True))
            finally:
                try:
                    await complete_cleanup(self._exit())
                except Exception as exc:
                    print_error("Failed to clean up interpreter.", exc=exc)

    async def _remove_failed_session(self) -> None:
        try:
            await _client_sessions_service.remove_client_session_by_client_session_id(
                client_session_id=self.client_session.client_session_id
            )
        except BaseClientError as exc:
            print_error("Failed to log out remote session during cleanup.", exc=exc)

    async def _handle_revoked_session(self) -> ExitClientSessionSignal:
        print_info(
            "Current session access was remotely revoked. Removing current "
            "session and returning to disconnected interpreter..."
        )
        await self._remove_failed_session()
        return ExitClientSessionSignal()

    async def _run(self) -> InterpreterSignal:
        try:
            await self._enter()

            while True:
                try:
                    await self._loop()

                    input_string = await self._get_complete_input()
                    if not input_string:
                        continue
                    parsed_command = self._parse_input_string(input_string=input_string)
                    interpreter_signal = await self._dispatch_command(
                        parsed_command=parsed_command,
                    )
                    match interpreter_signal:
                        case ContinueSignal():
                            continue
                        case InterpreterSignal():
                            return interpreter_signal
                        case _:
                            raise AssertionError(
                                "Unsupported interpreter signal returned from command. "
                                f"Received signal '{interpreter_signal}'",
                            )
                except KeyboardInterrupt:
                    print_error(
                        "Keyboard interrupt ignored. Use 'exit' to exit the "
                        "interpreter.",
                    )
                except RestAPIOperationError as exc:
                    print_error(f"{exc}")
                    if exc.detail:
                        console.print(
                            Columns(
                                [
                                    Text("╰─", style="bold cyan"),
                                    Panel(
                                        Pretty(exc.detail),
                                        title="Error Detail",
                                        style="bold cyan",
                                        expand=False,
                                        title_align="left",
                                    ),
                                ],
                                expand=False,
                                padding=(0, 0),
                            )
                        )

                    # Session access revoked mid-session or JWT invalidated on restart.
                    if exc.status_code == 401:
                        return await self._handle_revoked_session()
                except RestAPIConnectionError:
                    raise
                except RestAPIError as exc:
                    print_error(str(exc))
        except RestAPIOperationError as exc:
            if exc.status_code == 401:
                return await self._handle_revoked_session()
            print_error(str(exc))
            return ExitClientSessionSignal()
        # Check for case where connection to the remote server was lost mid-session
        except RestAPIConnectionError, ClientConnectionError, ConnectionClosed:
            print_error(
                "Connection to server lost. Removing current session and returning "
                "to disconnected interpreter..."
            )
            await self._remove_failed_session()
            return ExitClientSessionSignal()
        except RestAPIError as exc:
            print_error(str(exc))
            return ExitClientSessionSignal()
        except WebsocketsAPIConnectionError:
            raise
        except Exception as exc:
            print_error(
                "Unhandled exception occurred",
                exc=exc,
            )
            console.print_exception(show_locals=True)
            print_info("Exiting...")
            raise

        raise AssertionError(
            "Interpreter REPL loop broke out without returning a valid interpreter "
            "signal."
        )


# Repository resources (assets, artifacts and payloads) belong to the server rather
# than to any one interpreter, so every connected interpreter registers the resource
# management commands and resolves the resource ID autocompletes they declare. Both are
# handled here rather than by the individual interpreters so that no interpreter can be
# left without them.
class BaseConnectedInterpreter(_BaseInterpreter[ClientSession]):
    completion_collections = ("assets", "artifacts", "payloads")

    def __init__(
        self,
        prompt: PromptMessage,
        commands: list[BaseCommand],
        client_session: ClientSession,
        interpreter_context: BaseInterpreterContext,
        *,
        prompt_reader: PromptReader | None = None,
    ):
        provider = getattr(client_session, "completion_data_provider", None)
        if provider is None:
            provider = CompletionDataProvider(client_session.rest_api)
            client_session.completion_data_provider = provider
        self._completion_data = provider
        self._completion_view: CompletionDataView | None = None
        self._event_subscriptions: list[dict[str, EventHandler]] = []

        registered_command_names = {command.name for command in commands}
        super().__init__(
            prompt=prompt,
            commands=commands
            + [
                command
                for command in RESOURCE_MANAGEMENT_COMMANDS
                if command.name not in registered_command_names
            ],
            client_session=client_session,
            interpreter_context=interpreter_context,
            prompt_reader=prompt_reader,
        )

    def get_autocomplete_resolutions(self) -> AutocompleteResolutions:
        return (
            super().get_autocomplete_resolutions()
            | self._completion_data.resolutions(self.completion_collections)
        )

    def on_completion_data_updated(self, collection: str) -> None: ...

    def _completion_data_changed(self, collection: str) -> None:
        self.refresh_autocomplete()
        self.on_completion_data_updated(collection)

    def _completion_data_error(self, collection: str, exc: Exception) -> None:
        print_error(
            f"Failed to refresh {collection.replace('_', ' ')} completion data.",
            exc=exc,
        )

    async def _subscribe_to_events(
        self, event_handlers: dict[str, EventHandler]
    ) -> None:
        await self.client_session.websockets_api.subscribe_to_events(event_handlers)
        self._event_subscriptions.append(event_handlers)

    async def _enter(self) -> None:
        self._completion_view = self._completion_data.create_view(
            self.completion_collections,
            on_change=self._completion_data_changed,
            on_error=self._completion_data_error,
        )
        await self._completion_view.start(self._subscribe_to_events)
        await super()._enter()

    async def _exit(self) -> None:
        error = None
        try:
            view = getattr(self, "_completion_view", None)
            if view is not None:
                try:
                    await view.close()
                except Exception as exc:
                    error = exc
                self._completion_view = None
            while self._event_subscriptions:
                handlers = self._event_subscriptions.pop()
                try:
                    if self.client_session.websockets_api.connected:
                        await (
                            self.client_session.websockets_api.unsubscribe_from_events(
                                handlers
                            )
                        )
                except Exception as exc:
                    error = error or exc
        finally:
            await super()._exit()
        if error is not None:
            raise error


class BaseDisconnectedInterpreter(_BaseInterpreter[None]): ...
