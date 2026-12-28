from pathlib import Path

import consortium.client.client_config as client_config_module
import consortium.client.client_singletons as client_singletons
from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    ConsortiumAPIError,
    RestAPIError,
)
from consortium.client.client_session import ClientSession
from consortium.client.exceptions.client_session_exceptions import (
    BaseClientSessionError,
)
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.interpreters import (
    AgentsInterpreter,
    GeneratorsInterpreter,
    HomeInterpreter,
    InteractAgentInterpreter,
    ListenersInterpreter,
    UseAgentTemplateInterpreter,
    UseListenerTemplateInterpreter,
)
from consortium.client.interpreters.disconnected_interpreter import (
    DisconnectedInterpreter,
)
from consortium.client.models.client_models import ClientConfig, ServerConfig
from consortium.client.models.interpreter_signal_models import (
    ExitClientSessionSignal,
    ExitClientSignal,
    InterpreterSignal,
    SwitchAgentsInterpreterSignal,
    SwitchClientSessionSignal,
    SwitchGeneratorsInterpreterSignal,
    SwitchHomeInterpreterSignal,
    SwitchInteractAgentInterpreterSignal,
    SwitchListenersInterpreterSignal,
    SwitchUseAgentTemplateInterpreterSignal,
    SwitchUseListenerTemplateInterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.ui.banner import display_banner
from consortium.client.ui.messages import print_error, print_info, print_success
from consortium.client.ui.progress import with_spinner
from consortium.client.utils.environment_utils import (
    print_containerized_working_directory_notice,
)


class Client:
    def __init__(
        self,
        config: ClientConfig,
        config_path: Path,
        # Its name and details, or None to start without a connection.
        startup_server: tuple[str, ServerConfig] | None,
    ):
        self._client_sessions_service = client_singletons.client_sessions_service
        self._client_sessions_service.servers = config.servers
        self._startup_server = startup_server
        base_aliases = client_config_module.aliases_from_config(
            config=config.aliases, source=config_path
        )
        try:
            saved_aliases = client_config_module.load_saved_aliases()
        except ConfigLoadError as exc:
            print_error(f"Failed to load client aliases. {exc}")
            saved_aliases = {}
        self._repl_state = ReplState(
            aliases=base_aliases | saved_aliases,
            base_aliases=base_aliases,
            config_path=config_path,
        )

    @with_spinner()
    async def _connect(self, name: str, server: ServerConfig) -> ClientSession | None:
        try:
            client_session = await self._client_sessions_service.create_client_session(
                username=server.username,
                password=server.password,
                remote_host=server.remote_host,
                remote_port=server.remote_port,
                use_tls=server.use_tls,
                tls_ca_file=server.tls_ca_file,
            )
        except (BaseClientSessionError, ConsortiumAPIError) as exc:
            print_error(
                f"Failed to login to server at "
                f"{server.remote_host}:{server.remote_port} as '{server.username}'.",
                exc=exc,
            )
            return None

        client_session.name = name
        print_success(
            f"Logged in to server at "
            f"{server.remote_host}:{server.remote_port} as '{server.username}'.",
        )
        return client_session

    async def _run_disconnected_interpreter(self) -> InterpreterSignal:
        return await DisconnectedInterpreter(repl_state=self._repl_state).run()

    async def _handle_client_session(
        self,
        client_session: ClientSession,
    ) -> InterpreterSignal:
        interpreter = HomeInterpreter(
            client_session=client_session,
            repl_state=self._repl_state,
        )

        while True:
            interpreter_signal = await interpreter.run()

            match interpreter_signal:
                case (
                    ExitClientSignal()
                    | ExitClientSessionSignal()
                    | SwitchClientSessionSignal()
                ):
                    return interpreter_signal
                case SwitchHomeInterpreterSignal():
                    interpreter = HomeInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                    )
                case SwitchListenersInterpreterSignal():
                    interpreter = ListenersInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                    )
                case SwitchAgentsInterpreterSignal():
                    interpreter = AgentsInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                    )
                case SwitchGeneratorsInterpreterSignal():
                    interpreter = GeneratorsInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                    )
                case SwitchUseAgentTemplateInterpreterSignal():
                    interpreter = UseAgentTemplateInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                        agent_template=interpreter_signal.agent_template,
                    )
                case SwitchUseListenerTemplateInterpreterSignal():
                    interpreter = UseListenerTemplateInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                        listener_template=interpreter_signal.listener_template,
                    )
                case SwitchInteractAgentInterpreterSignal():
                    interpreter = InteractAgentInterpreter(
                        client_session=client_session,
                        repl_state=self._repl_state,
                        agent=interpreter_signal.agent,
                    )
                case _:
                    raise AssertionError(
                        "Failed to handle return signal from interpreter. The return "
                        f"signal '{interpreter_signal}' is not supported."
                    )

    async def _disconnect_all_sessions(self) -> None:
        connected_sessions = [
            client_session
            for client_session in self._client_sessions_service.get_all_client_sessions()
            if client_session.connected
        ]
        if not connected_sessions:
            return

        print_info("Disconnecting all client sessions...")
        for client_session in connected_sessions:
            try:
                await self._client_sessions_service.remove_client_session_by_client_session_id(
                    client_session_id=client_session.client_session_id
                )
                print_success(
                    f"Disconnected client session {client_session}",
                )
            except Exception as exc:
                print_error(
                    f"Error disconnecting client session {client_session}.", exc=exc
                )

    async def run(self) -> None:
        try:
            client_session = None
            if self._startup_server is None:
                print_info(
                    "The client configuration has no servers. Use `session connect` to "
                    "connect to one."
                )
            else:
                name, server = self._startup_server
                client_session = await self._connect(name=name, server=server)
            try:
                await display_banner(
                    rest_api=client_session.rest_api
                    if client_session is not None
                    else None,
                )
            except RestAPIError as exc:
                print_error("Failed to display startup banner.", exc=exc)
            print_containerized_working_directory_notice()

            # Run the initial interpreter. Either we run a special disconnected interpreter
            # that can run independently of any client session in the case where a
            # connection failed, or we run the client session's own interpreter loop for a
            # successful initial connection.
            if client_session is None:
                interpreter_signal = await self._run_disconnected_interpreter()
            else:
                interpreter_signal = await self._handle_client_session(
                    client_session=client_session,
                )

            # Based on successive client session return statuses decide whether to continue
            # running client sessions or not.
            while True:
                match interpreter_signal:
                    case ExitClientSignal():
                        return
                    case ExitClientSessionSignal():
                        interpreter_signal = await self._run_disconnected_interpreter()
                    case SwitchClientSessionSignal() as previous_interpreter_signal:
                        try:
                            # The client connection switched to has no guarantee of being
                            # valid
                            interpreter_signal = await self._handle_client_session(
                                client_session=previous_interpreter_signal.client_session
                            )
                        except RestAPIError as exc:
                            print_error(
                                f"Failed to switch to client session "
                                f"{previous_interpreter_signal.client_session}.",
                                exc=exc,
                            )
                            print_info(
                                "Switching to disconnected interpreter due to error raised "
                                + "while switching client sessions..."
                            )
                            interpreter_signal = (
                                await self._run_disconnected_interpreter()
                            )
                    case _:
                        raise AssertionError(
                            "Failed to handle return signal from interpreter. The return "
                            f"signal '{interpreter_signal}' is not supported."
                        )
        finally:
            await complete_cleanup(self._disconnect_all_sessions())
