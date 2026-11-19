from unittest.mock import Mock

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
    resolve_autocompletes,
)
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.repl_interface.lexer import scan_tokens, tokenize


def _apply_completion(document, completion):
    return (
        document.text[: document.cursor_position + completion.start_position]
        + completion.text
        + document.text[document.cursor_position :]
    )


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
def test_completion_traversal_uses_execution_token_rules(text):
    completer = CustomCompleter({"cmd": {"two words": {"next": None}}})
    document = Document(text)

    completions = list(completer.get_completions(document, CompleteEvent()))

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
def test_completed_values_round_trip_through_the_lexer(value, prefix):
    completer = CustomCompleter({"cmd": {value: None}})
    document = Document("cmd " + prefix)

    completions = list(completer.get_completions(document, CompleteEvent()))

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
def test_completion_traversal_preserves_literal_paths_and_nonseparator_whitespace(
    text, value
):
    completer = CustomCompleter({"cmd": {value: {"next": None}}})
    document = Document(text)

    (completion,) = completer.get_completions(document, CompleteEvent())

    assert tokenize(_apply_completion(document, completion)).tokens == [
        "cmd",
        value,
        "next",
    ]


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("value", ["two\\", r"two\'quotes", r"two\\slashes"])
def test_completion_preserves_open_quote_state_and_existing_closing_quote(quote, value):
    completer = CustomCompleter({"cmd": {value: None}})
    prefix = "cmd " + quote + "tw"
    document = Document(prefix + quote + " tail", cursor_position=len(prefix))

    (completion,) = completer.get_completions(document, CompleteEvent())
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


def test_single_quoted_unc_completion_preserves_backslashes_as_typed():
    value = r"\\server\share\folder"
    completer = CustomCompleter({"cmd": {value: None}})
    document = Document(r"cmd '\\server\share\fo'")

    (completion,) = completer.get_completions(document, CompleteEvent())

    assert completion.text == "'" + value + "'"
    assert tokenize(_apply_completion(document, completion)).tokens == ["cmd", value]


def test_empty_quoted_branch_is_not_skipped():
    completer = CustomCompleter({"cmd": {"": {"next": None}}})
    document = Document('cmd "" n')

    (completion,) = completer.get_completions(document, CompleteEvent())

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
def test_path_completion_preserves_quoted_and_escaped_arguments(
    tmp_path, text, closing_quote, arguments
):
    directory = tmp_path / "My Folder"
    directory.mkdir()
    (directory / "file name.txt").touch()
    completer = CustomCompleter({"open": None})
    completer._path_completer = PathCompleter(get_paths=lambda: [str(tmp_path)])
    document = Document(text)

    completions = list(completer.get_completions(document, CompleteEvent()))

    assert len(completions) == 1
    completed = _apply_completion(document, completions[0]) + closing_quote
    assert tokenize(completed).tokens == ["open", *arguments]


def test_completion_in_a_quoted_argument_preserves_text_after_the_cursor():
    completer = CustomCompleter({"cmd": {"two words": None}})
    document = Document('cmd "two w" tail', cursor_position=len('cmd "two w'))

    (completion,) = completer.get_completions(document, CompleteEvent())

    assert _apply_completion(document, completion) == 'cmd "two words" tail'


@pytest.mark.parametrize(
    "prefix",
    ['cmd "two words" ', "cmd two\\ words\t", "\tcmd\t'two words'\t"],
)
def test_custom_completer_receives_remaining_document_and_preserves_completion(prefix):
    delegate = _RecordingCompleter()
    subtree = resolve_autocompletes(
        normalize_autocompletes([Autocomplete.AGENT_ID, delegate]),
        {Autocomplete.AGENT_ID: ["two words"]},
    )
    completer = CustomCompleter({"cmd": subtree})
    completer._path_completer = Mock(spec=Completer)
    document = Document(
        prefix + "first sec tail", cursor_position=len(prefix + "first sec")
    )
    event = CompleteEvent(completion_requested=True)

    completions = list(completer.get_completions(document, event))

    assert completions == [delegate.completion]
    assert completions[0] is delegate.completion
    assert delegate.documents[0].text == "first sec tail"
    assert delegate.documents[0].cursor_position == len("first sec")
    assert delegate.events == [event]
    assert _apply_completion(document, completions[0]) == prefix + "first second tail"
    completer._path_completer.get_completions.assert_not_called()


def test_custom_completer_is_called_immediately_after_its_command():
    delegate = _RecordingCompleter()
    delegate.completion = Completion("value")
    completer = CustomCompleter({"cmd": delegate})

    assert list(completer.get_completions(Document("cmd "), CompleteEvent())) == [
        delegate.completion
    ]
    assert delegate.documents[0].text == ""
    assert completer.in_command_position("cmd ")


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
def test_custom_completer_preserves_literal_whitespace_and_quoting(remainder):
    delegate = _RecordingCompleter()
    completer = CustomCompleter({"cmd": delegate})
    document = Document(
        "cmd \t" + remainder, cursor_position=len("cmd \t" + remainder) - 5
    )

    (completion,) = completer.get_completions(document, CompleteEvent())

    assert completion is delegate.completion
    assert delegate.documents[0].text == remainder
    assert delegate.documents[0].cursor_position == len(remainder) - 5


@pytest.mark.parametrize(
    ("text", "automatic"),
    [
        ("", True),
        ("c", True),
        ("cmd ", True),
        ("cmd value", True),
        ("path ", False),
        ('path "two ', False),
        ("unknown ", False),
    ],
)
def test_automatic_completion_distinguishes_declared_providers_from_path_fallback(
    text, automatic
):
    completer = CustomCompleter({"cmd": _RecordingCompleter(), "path": None})

    assert completer.in_command_position(text) is automatic


def test_refresh_replaces_the_completion_tree():
    completer = CustomCompleter({"old": None})
    completer.set_completions_dict({"new": None})
    document = Document("")

    (completion,) = completer.get_completions(document, CompleteEvent())

    assert completion.text == "new"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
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
    completer = CustomCompleter({"cmd": delegate})
    completions = completer.get_completions_async(Document("cmd sec"), CompleteEvent())

    assert await anext(completions) is delegate.completion
    await completions.aclose()

    assert delegate.documents[0].text == "sec"
    assert delegate.closed


@pytest.mark.anyio
async def test_async_builtin_completion_uses_the_same_quoting():
    completer = CustomCompleter({"cmd": {"two words": None}})
    document = Document("cmd tw")

    completions = [
        completion
        async for completion in completer.get_completions_async(
            document, CompleteEvent()
        )
    ]

    assert len(completions) == 1
    assert tokenize(_apply_completion(document, completions[0])).tokens == [
        "cmd",
        "two words",
    ]
