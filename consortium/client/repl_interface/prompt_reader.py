from collections import deque
from collections.abc import Callable

from prompt_toolkit import ANSI, HTML, PromptSession, print_formatted_text
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer
from prompt_toolkit.history import History
from prompt_toolkit.patch_stdout import patch_stdout

from consortium.client.exceptions.client_interpreter_exceptions import (
    UnclosedQuotesError,
)
from consortium.client.repl_interface.lexer import tokenize

type PromptMessage = str | ANSI | HTML | list[tuple[str, str]]


class PromptReader:
    def __init__(
        self,
        prompt: PromptMessage,
        completer: Completer | None = None,
        toolbar_callback: Callable[[], HTML] | None = None,
        resource_commands: deque[str] | None = None,
        history: History | None = None,
    ):
        self._prompt = prompt
        self._completer = completer
        self._toolbar_callback = toolbar_callback
        self._resource_commands = resource_commands
        self._history = history
        self._prompt_session: PromptSession | None = None

    # PromptSession() eagerly binds AppSession I/O and opens Win32 console handles
    # (failing without a console); deferring it keeps init side-effect-free, skips
    # terminal setup for queued .rc runs, and binds the active AppSession on read.
    def _get_prompt_session(self) -> PromptSession:
        if self._prompt_session is None:
            self._prompt_session = PromptSession(
                message=self._prompt,
                completer=self._completer,
                history=self._history,
                auto_suggest=AutoSuggestFromHistory(),
                bottom_toolbar=self._toolbar_callback,
                complete_while_typing=self._completer is not None,
            )
        return self._prompt_session

    async def read_raw_input(self, multiline_input: bool = False) -> str:
        if self._resource_commands:
            input_string = self._resource_commands.popleft()
            print_formatted_text(
                HTML("<b><ansimagenta>[RC]</ansimagenta></b>"),
                ". " if multiline_input else self._prompt,
                end="",
            )
            print_formatted_text(input_string)
            return input_string

        prompt_session = self._get_prompt_session()
        with patch_stdout(raw=True):
            return await prompt_session.prompt_async(
                message=". " if multiline_input else self._prompt
            )

    async def read_complete_input(self) -> str:
        input_string = await self.read_raw_input()
        try:
            tokenize(input_string=input_string)
            return input_string
        except UnclosedQuotesError:
            pass

        try:
            while True:
                input_string += "\n" + await self.read_raw_input(multiline_input=True)
                try:
                    tokenize(input_string=input_string)
                    return input_string
                except UnclosedQuotesError:
                    continue
        finally:
            # prompt_async(message=...) mutates the session, including on interruption.
            if self._prompt_session is not None:
                self._prompt_session.message = self._prompt
