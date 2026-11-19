from collections.abc import AsyncGenerator, Iterable
from contextlib import aclosing

from prompt_toolkit.application.current import get_app
from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    PathCompleter,
    WordCompleter,
)
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition

from consortium.client.repl_interface.lexer import TOKEN_WHITESPACE, Token, scan_tokens

type CompletionsDict = dict[str, None | Completer | CompletionsDict]


class CustomCompleter(Completer):
    def __init__(self, completions_dict: CompletionsDict):
        self._completions_dict = completions_dict
        self._path_completer = PathCompleter(expanduser=True)

    def set_completions_dict(self, completions_dict: CompletionsDict) -> None:
        self._completions_dict = completions_dict

    def _resolve_context(
        self, text: str
    ) -> tuple[CompletionsDict | Completer | None, Token, int]:
        tokens = scan_tokens(text)
        if tokens and tokens[-1].end == len(text):
            active_token = tokens.pop()
        else:
            active_token = Token("", len(text), len(text))

        current: CompletionsDict | Completer | None = self._completions_dict
        remainder_start = 0
        for token in tokens:
            if not isinstance(current, dict):
                break
            current = current.get(token.value)
            remainder_start = token.end

        return current, active_token, remainder_start

    def in_command_position(self, text: str) -> bool:
        # Declared completions open while typing; fallback paths wait for Tab.
        current, _, _ = self._resolve_context(text)
        return current is not None

    def _completion_target(
        self, document: Document
    ) -> tuple[Completer, Document, Token | None]:
        current, token, remainder_start = self._resolve_context(
            document.text_before_cursor
        )
        if isinstance(current, Completer):
            while (
                remainder_start < document.cursor_position
                and document.text[remainder_start] in TOKEN_WHITESPACE
            ):
                remainder_start += 1
            return (
                current,
                Document(
                    document.text[remainder_start:],
                    cursor_position=document.cursor_position - remainder_start,
                ),
                None,
            )

        completer = (
            WordCompleter(list(current), ignore_case=True, sentence=True)
            if isinstance(current, dict)
            else self._path_completer
        )
        return completer, Document(token.value), token

    @staticmethod
    def _encode_completion(
        completion: Completion, token: Token, document: Document
    ) -> Completion:
        value = (
            token.value[: len(token.value) + completion.start_position]
            + completion.text
        )
        raw_token = document.text[token.start : token.end]
        quote = token.unclosed_quote
        if quote is None and raw_token[:1] in ("'", '"'):
            quote = raw_token[0]

        # Re-encode the token so spaces, quotes and escapes survive execution.
        if quote is not None:
            if quote == "'":
                # Leave literal quoting to insert an apostrophe, then reopen it.
                text = "'" + value.replace("'", "'\\''")
            else:
                text = '"' + value.replace("\\", "\\\\").replace('"', '\\"')
            if token.unclosed_quote is None:
                text += quote
        else:
            text = (
                "".join(
                    "\\" + char if char in TOKEN_WHITESPACE or char in "\\\"'" else char
                    for char in value
                )
                or '""'
            )

        return Completion(
            text=text,
            start_position=token.start - document.cursor_position,
            display=completion.display,
            display_meta=lambda: completion.display_meta,
            style=completion.style,
            selected_style=completion.selected_style,
        )

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        completer, sub_document, token = self._completion_target(document)
        for completion in completer.get_completions(sub_document, complete_event):
            yield (
                completion
                if token is None
                else self._encode_completion(completion, token, document)
            )

    async def get_completions_async(
        self, document: Document, complete_event: CompleteEvent
    ) -> AsyncGenerator[Completion]:
        completer, sub_document, token = self._completion_target(document)
        async with aclosing(
            completer.get_completions_async(sub_document, complete_event)
        ) as completions:
            async for completion in completions:
                yield (
                    completion
                    if token is None
                    else self._encode_completion(completion, token, document)
                )


def custom_completer_filter_builder(custom_completer: CustomCompleter):
    @Condition
    def custom_completer_filter() -> bool:
        try:
            text = get_app().current_buffer.document.text_before_cursor
            return custom_completer.in_command_position(text)
        except Exception:
            return True

    return custom_completer_filter
