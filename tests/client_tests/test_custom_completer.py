from unittest.mock import AsyncMock, Mock

import pytest
from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    PathCompleter,
)
from prompt_toolkit.document import Document

from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    normalize_autocompletes,
)
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.repl_interface.lexer import scan_tokens, tokenize

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _apply_completion(document, completion):
    return (
        document.text[: document.cursor_position + completion.start_position]
        + completion.text
        + document.text[document.cursor_position :]
    )


async def _collect(completer, document, event=None):
    event = event if event is not None else CompleteEvent(completion_requested=True)
    return [
        completion
        async for completion in completer.get_completions_async(document, event)
    ]


class _RecordingCompleter(Completer):
    def __init__(self):
        self.documents = []
        self.events = []
        self.completion = Completion(
            "second",
            start_position=-3,
            display="Second",
            display_meta="Custom value",
            style="class:custom",
            selected_style="class:selected",
        )

    def get_completions(self, document, complete_event):
        self.documents.append(document)
        self.events.append(complete_event)
        yield self.completion


@pytest.mark.parametrize(
    "text",
    [
        'cmd "two words" ne',
        "cmd 'two words' ne",
        r"cmd two\ words ne",
        "\tcmd\ttwo\\ words\tne",
        'cmd "two words"\nne',
    ],
)
async def test_completion_traversal_uses_execution_token_rules(text):
    completer = CustomCompleter(lambda: {"cmd": {"two words": {"next": None}}})
    document = Document(text)

    completions = await _collect(completer, document)

    assert len(completions) == 1
    assert tokenize(_apply_completion(document, completions[0])).tokens == [
        "cmd",
        "two words",
        "next",
    ]


@pytest.mark.parametrize(
    "value",
    [
        "two words",
        'two"quotes',
        "two'quotes",
        r"two\slashes",
        r"two\\slashes",
        r"two\n\t",
        "two\\",
        r"two\'quotes",
        r"two\ words",
        "two\ttabs",
        "two\nlines",
        "two\u00a0words",
        "two\u2003words",
        "two\vwords",
        "two\fwords",
    ],
)
@pytest.mark.parametrize("prefix", ["tw", '"tw"', "'tw'"])
async def test_completed_values_round_trip_through_the_lexer(value, prefix):
    completer = CustomCompleter(lambda: {"cmd": {value: None}})
    document = Document("cmd " + prefix)

    completions = await _collect(completer, document)

    assert len(completions) == 1
    assert tokenize(_apply_completion(document, completions[0])).tokens == [
        "cmd",
        value,
    ]
    assert completions[0].display_text == value


@pytest.mark.parametrize(
    ("text", "value"),
    [
        (r"cmd 'C:\dir\' ne", "C:\\dir\\"),
        (r'cmd "C:\dir\\" ne', "C:\\dir\\"),
        (r"cmd '\\server\share' ne", r"\\server\share"),
        (r"cmd 'it'\''s' ne", "it's"),
        ("cmd two\u00a0words ne", "two\u00a0words"),
    ],
)
async def test_completion_traversal_preserves_literal_paths_and_nonseparator_whitespace(
    text, value
):
    completer = CustomCompleter(lambda: {"cmd": {value: {"next": None}}})
    document = Document(text)

    (completion,) = await _collect(completer, document)

    assert tokenize(_apply_completion(document, completion)).tokens == [
        "cmd",
        value,
        "next",
    ]


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("value", ["two\\", r"two\'quotes", r"two\\slashes"])
async def test_completion_preserves_open_quote_state_and_existing_closing_quote(
    quote, value
):
    completer = CustomCompleter(lambda: {"cmd": {value: None}})
    prefix = "cmd " + quote + "tw"
    document = Document(prefix + quote + " tail", cursor_position=len(prefix))

    (completion,) = await _collect(completer, document)
    completed_prefix = (
        prefix[: len(prefix) + completion.start_position] + completion.text
    )
    token = scan_tokens(completed_prefix)[-1]

    assert token.value == value
    assert token.unclosed_quote == quote
    assert tokenize(_apply_completion(document, completion)).tokens == [
        "cmd",
        value,
        "tail",
    ]


async def test_single_quoted_unc_completion_preserves_backslashes_as_typed():
    value = r"\\server\share\folder"
    completer = CustomCompleter(lambda: {"cmd": {value: None}})
    document = Document(r"cmd '\\server\share\fo'")

    (completion,) = await _collect(completer, document)

    assert completion.text == "'" + value + "'"
    assert tokenize(_apply_completion(document, completion)).tokens == ["cmd", value]


async def test_empty_quoted_branch_is_not_skipped():
    completer = CustomCompleter(lambda: {"cmd": {"": {"next": None}}})
    document = Document('cmd "" n')

    (completion,) = await _collect(completer, document)

    assert tokenize(_apply_completion(document, completion)).tokens == [
        "cmd",
        "",
        "next",
    ]


@pytest.mark.parametrize(
    ("text", "closing_quote", "arguments"),
    [
        ('open "My Folder/fi', '"', ["My Folder/file name.txt"]),
        ("open 'My Folder/fi", "'", ["My Folder/file name.txt"]),
        (r"open My\ Folder/fi", "", ["My Folder/file name.txt"]),
        ('open "My Folder/fi"', "", ["My Folder/file name.txt"]),
        ('open "" My\\ Folder/fi', "", ["", "My Folder/file name.txt"]),
        ("open previous My\\ Folder/fi", "", ["previous", "My Folder/file name.txt"]),
    ],
)
async def test_path_completion_preserves_quoted_and_escaped_arguments(
    tmp_path, text, closing_quote, arguments
):
    directory = tmp_path / "My Folder"
    directory.mkdir()
    (directory / "file name.txt").touch()
    completer = CustomCompleter(lambda: {"open": None})
    completer._path_completer = PathCompleter(get_paths=lambda: [str(tmp_path)])
    document = Document(text)

    completions = await _collect(
        completer, document, CompleteEvent(completion_requested=True)
    )

    assert len(completions) == 1
    completed = _apply_completion(document, completions[0]) + closing_quote
    assert tokenize(completed).tokens == ["open", *arguments]


async def test_completion_in_a_quoted_argument_preserves_text_after_the_cursor():
    completer = CustomCompleter(lambda: {"cmd": {"two words": None}})
    document = Document('cmd "two w" tail', cursor_position=len('cmd "two w'))

    (completion,) = await _collect(completer, document)

    assert _apply_completion(document, completion) == 'cmd "two words" tail'


@pytest.mark.parametrize(
    "prefix",
    ['cmd "two words" ', "cmd two\\ words\t", "\tcmd\t'two words'\t"],
)
async def test_custom_completer_receives_remaining_document_and_preserves_completion(
    prefix,
):
    delegate = _RecordingCompleter()
    subtree = normalize_autocompletes([Autocomplete.AGENT_ID, delegate])
    completer = CustomCompleter(
        lambda: {"cmd": subtree},
        resolver=AsyncMock(
            side_effect=lambda sentinel: (
                ["two words"] if sentinel is Autocomplete.AGENT_ID else ()
            )
        ),
    )
    completer._path_completer = Mock(spec=Completer)
    document = Document(
        prefix + "first sec tail", cursor_position=len(prefix + "first sec")
    )
    event = CompleteEvent(completion_requested=True)

    completions = await _collect(completer, document, event)

    assert completions == [delegate.completion]
    assert completions[0] is delegate.completion
    assert delegate.documents[0].text == "first sec tail"
    assert delegate.documents[0].cursor_position == len("first sec")
    assert delegate.events == [event]
    assert _apply_completion(document, completions[0]) == prefix + "first second tail"
    completer._path_completer.get_completions_async.assert_not_called()


async def test_custom_completer_is_called_immediately_after_its_command():
    delegate = _RecordingCompleter()
    delegate.completion = Completion("value")
    completer = CustomCompleter(lambda: {"cmd": delegate})

    assert await _collect(
        completer, Document("cmd "), CompleteEvent(text_inserted=True)
    ) == [delegate.completion]
    assert delegate.documents[0].text == ""


@pytest.mark.parametrize(
    "remainder",
    [
        "\u00a0sec tail",
        "\u2003sec tail",
        "\vsec tail",
        "\fsec tail",
        r"'C:\dir\' sec tail",
    ],
)
async def test_custom_completer_preserves_literal_whitespace_and_quoting(remainder):
    delegate = _RecordingCompleter()
    completer = CustomCompleter(lambda: {"cmd": delegate})
    document = Document(
        "cmd \t" + remainder, cursor_position=len("cmd \t" + remainder) - 5
    )

    (completion,) = await _collect(completer, document)

    assert completion is delegate.completion
    assert delegate.documents[0].text == remainder
    assert delegate.documents[0].cursor_position == len(remainder) - 5


@pytest.mark.parametrize(
    ("text", "expected_while_typing"),
    [
        ("", ["cmd", "path"]),
        ("c", ["cmd"]),
        ("cmd ", ["second"]),
        ("cmd value", ["second"]),
        ("path ", []),
        ('path "two ', []),
        ("unknown ", []),
    ],
)
async def test_while_typing_completes_declared_branches_and_defers_paths_to_tab(
    tmp_path, text, expected_while_typing
):
    (tmp_path / "two_file.txt").touch()
    completer = CustomCompleter(lambda: {"cmd": _RecordingCompleter(), "path": None})
    completer._path_completer = PathCompleter(get_paths=lambda: [str(tmp_path)])

    typing_results = await _collect(
        completer,
        Document(text),
        CompleteEvent(text_inserted=True, completion_requested=False),
    )
    assert [c.display_text for c in typing_results] == (
        ["Second"] if expected_while_typing == ["second"] else expected_while_typing
    )


async def test_callable_completion_root_reflects_live_tree_changes():
    root = {"old": None}
    completer = CustomCompleter(lambda: root)
    root = {"new": None}

    (completion,) = await _collect(completer, Document(""))

    assert completion.text == "new"


async def test_sync_get_completions_is_unsupported():
    completer = CustomCompleter(lambda: {"cmd": None})

    with pytest.raises(NotImplementedError):
        list(completer.get_completions(Document(""), CompleteEvent()))


async def test_async_custom_completion_is_delegated_and_closed():
    class AsyncCompleter(_RecordingCompleter):
        closed = False

        def get_completions(self, document, complete_event):
            raise AssertionError("Expected asynchronous delegation")

        async def get_completions_async(self, document, complete_event):
            self.documents.append(document)
            try:
                yield self.completion
                yield Completion("unused")
            finally:
                self.closed = True

    delegate = AsyncCompleter()
    completer = CustomCompleter(lambda: {"cmd": delegate})
    completions = completer.get_completions_async(Document("cmd sec"), CompleteEvent())

    assert await anext(completions) is delegate.completion
    await completions.aclose()

    assert delegate.documents[0].text == "sec"
    assert delegate.closed


async def test_async_resolver_only_evaluates_sentinels_on_active_branch():
    resolver = AsyncMock(
        side_effect=lambda sentinel: (
            {"listener-1": {"port": None}}
            if sentinel is Autocomplete.LISTENER_ID_WITH_PARAMETERS
            else ["should-not-run"]
        )
    )
    tree = {
        "update": normalize_autocompletes(
            {Autocomplete.LISTENER_ID_WITH_PARAMETERS: {"--value-type": None}}
        ),
        "other": normalize_autocompletes(Autocomplete.AGENT_ID),
    }
    completer = CustomCompleter(lambda: tree, resolver=resolver)

    completions = await _collect(
        completer,
        Document("update listener-1 "),
        CompleteEvent(text_inserted=True),
    )

    assert {c.text for c in completions} == {"port", "--value-type"}
    resolver.assert_awaited_once_with(Autocomplete.LISTENER_ID_WITH_PARAMETERS)


async def test_typing_past_unmatched_parameterized_id_skips_path_fallback_until_tab(
    tmp_path,
):
    (tmp_path / "file.txt").touch()
    completer = CustomCompleter(
        lambda: {
            "update": normalize_autocompletes(Autocomplete.LISTENER_ID_WITH_PARAMETERS)
        },
        resolver=AsyncMock(return_value={"listener-1": {"port": None}}),
    )
    completer._path_completer = PathCompleter(get_paths=lambda: [str(tmp_path)])
    document = Document("update unknown-id ")

    while_typing = await _collect(
        completer,
        document,
        CompleteEvent(text_inserted=True, completion_requested=False),
    )
    on_tab = await _collect(
        completer,
        document,
        CompleteEvent(text_inserted=False, completion_requested=True),
    )

    assert while_typing == []
    assert [c.text for c in on_tab] == ["file.txt"]
