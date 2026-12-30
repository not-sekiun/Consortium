import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import aclosing

from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    PathCompleter,
    WordCompleter,
)
from prompt_toolkit.document import Document

from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteDict,
    AutocompleteResolutionValue,
    DescribedCompleter,
    expand_autocomplete_node,
)
from consortium.client.repl_interface.lexer import TOKEN_WHITESPACE, Token, scan_tokens

type AutocompleteResolver = Callable[
    [Autocomplete], Awaitable[AutocompleteResolutionValue]
]


class CustomCompleter(Completer):
    def __init__(
        self,
        completions: Callable[[], AutocompleteDict],
        resolver: AutocompleteResolver | None = None,
    ):
        self._completions = completions
        self._resolver = resolver
        self._path_completer = PathCompleter(expanduser=True)

    async def _expand(self, node: AutocompleteDict) -> AutocompleteDict:
        sentinels = [key for key in node if isinstance(key, Autocomplete)]
        if not sentinels:
            return node
        if self._resolver is None:
            return expand_autocomplete_node(node, {})
        values = await asyncio.gather(
            *(self._resolver(sentinel) for sentinel in sentinels)
        )
        return expand_autocomplete_node(node, dict(zip(sentinels, values, strict=True)))

    async def _resolve_context(
        self, text: str
    ) -> tuple[AutocompleteDict | Completer | None, Token, int]:
        tokens = scan_tokens(text)
        if tokens and tokens[-1].end == len(text):
            active_token = tokens.pop()
        else:
            active_token = Token("", len(text), len(text))

        current: AutocompleteDict | Completer | None = self._completions()
        remainder_start = 0
        for token in tokens:
            if not isinstance(current, dict):
                break
            current = (await self._expand(current)).get(token.value)
            remainder_start = token.end
        return current, active_token, remainder_start

    async def _completion_target(
        self, document: Document, complete_event: CompleteEvent
    ) -> tuple[Completer, Document, Token | None] | None:
        current, token, remainder_start = await self._resolve_context(
            document.text_before_cursor
        )
        if isinstance(current, DescribedCompleter) and not current.offers_values:
            current = None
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

        if isinstance(current, dict):
            expanded = await self._expand(current)
            return (
                WordCompleter(
                    list(expanded),
                    ignore_case=True,
                    sentence=True,
                    meta_dict={
                        word: subtree.description
                        for word, subtree in expanded.items()
                        if isinstance(word, str)
                        and isinstance(subtree, DescribedCompleter)
                    },
                ),
                Document(token.value),
                token,
            )

        # Declared completions open while typing; path fallback waits for Tab.
        if not complete_event.completion_requested:
            return None
        return self._path_completer, Document(token.value), token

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

    # Must be defined since it's an abstract method so we cannot just define the async
    # get completions method
    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        raise NotImplementedError("Use get_completions_async.")

    async def get_completions_async(
        self, document: Document, complete_event: CompleteEvent
    ) -> AsyncGenerator[Completion]:
        target = await self._completion_target(document, complete_event)
        if target is None:
            return
        completer, sub_document, token = target
        async with aclosing(
            completer.get_completions_async(sub_document, complete_event)
        ) as completions:
            async for completion in completions:
                yield (
                    completion
                    if token is None
                    else self._encode_completion(completion, token, document)
                )
