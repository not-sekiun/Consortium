import pytest

from consortium.client.exceptions.client_interpreter_exceptions import (
    UnclosedQuotesError,
)
from consortium.client.repl_interface.lexer import scan_tokens, tokenize
from consortium.client.repl_interface.parser import parse


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        (" \t\n\r ", []),
        ("cmd \"\" '' tail", ["cmd", "", "", "tail"]),
        ('cmd a""b "two words"', ["cmd", "ab", "two words"]),
        ('cmd a"b c"d', ["cmd", "ab cd"]),
        ("""cmd a'b c'd""", ["cmd", "ab cd"]),
        ("cmd\tone\ntwo\rthree", ["cmd", "one", "two", "three"]),
        ('cmd "one\ntwo"', ["cmd", "one\ntwo"]),
        (r"cmd one\ two", ["cmd", "one two"]),
        ("cmd one\\\ttwo", ["cmd", "one\ttwo"]),
        ("cmd one\\\ntwo", ["cmd", "one\ntwo"]),
        ("cmd one\\\rtwo", ["cmd", "one\rtwo"]),
        (r"cmd one\"two", ["cmd", 'one"two']),
        (r"cmd one\'two", ["cmd", "one'two"]),
        (r'cmd "say \"hi\""', ["cmd", 'say "hi"']),
        (r'''cmd "one\'two"''', ["cmd", r"one\'two"]),
        (r'cmd "one\ two"', ["cmd", r"one\ two"]),
        (r"cmd 'one\ two'", ["cmd", r"one\ two"]),
        (r"cmd 'it'\''s'", ["cmd", "it's"]),
        (r"cmd C:\temp\new.txt", ["cmd", r"C:\temp\new.txt"]),
        (r'cmd "C:\temp\new.txt"', ["cmd", r"C:\temp\new.txt"]),
        (r"cmd 'C:\dir\'", ["cmd", "C:\\dir\\"]),
        (r'cmd "C:\dir\\"', ["cmd", "C:\\dir\\"]),
        (r"cmd C:\dir\ x", ["cmd", r"C:\dir x"]),
        (r"cmd C:\dir\\ x", ["cmd", "C:\\dir\\", "x"]),
        (r"cmd C:\dir\\\ x", ["cmd", "C:\\dir\\ x"]),
        (r"cmd C:\\work\\file", ["cmd", r"C:\work\file"]),
        (r"cmd \\server\share", ["cmd", r"\server\share"]),
        (r"cmd \\\\server\share", ["cmd", r"\\server\share"]),
        (r"cmd '\\server\share'", ["cmd", r"\\server\share"]),
        ("cmd value\\", ["cmd", "value\\"]),
        ("cmd \\", ["cmd", "\\"]),
        ('cmd ""\\', ["cmd", "\\"]),
    ],
)
def test_tokenize_preserves_argument_content(text, expected):
    result = tokenize(text)

    assert result.tokens == expected
    assert result.raw_input == text


@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_backslash_letters_never_become_control_characters(quote):
    value = r"\n\t\r\q"
    assert tokenize(f"cmd {quote}{value}{quote}").tokens == ["cmd", value]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        (r"cmd a\\b", r"a\b"),
        (r'cmd "a\\b"', r"a\b"),
        (r"cmd 'a\\b'", r"a\\b"),
    ],
)
def test_backslash_escaping_depends_on_quote_context(text, value):
    assert tokenize(text).tokens == ["cmd", value]


@pytest.mark.parametrize("whitespace", ["\u00a0", "\u2003", "\v", "\f"])
def test_other_whitespace_is_literal_and_cannot_be_escaped(whitespace):
    value = f"one{whitespace}two"
    escaped = f"one\\{whitespace}two"

    assert tokenize(f"cmd {value} {escaped}").tokens == ["cmd", value, escaped]


@pytest.mark.parametrize("whitespace", ["\u00a0", "\u2003", "\v", "\f"])
def test_parser_retains_tokens_containing_only_nonseparator_whitespace(whitespace):
    parsed = parse(tokenize(whitespace))

    assert parsed.command == whitespace
    assert parsed.arguments == []
    assert parsed.raw_input == whitespace


@pytest.mark.parametrize(
    "text",
    ['cmd "', "cmd 'value", 'cmd "value\\', r'cmd "C:\dir\"', r"cmd 'one\'two'"],
)
def test_execution_rejects_unclosed_quotes(text):
    with pytest.raises(UnclosedQuotesError):
        tokenize(text)


def test_scanner_retains_source_spans_and_unfinished_quote():
    text = ' \tcmd "" one\\ two "three four'
    tokens = scan_tokens(text)

    assert [token.value for token in tokens] == ["cmd", "", "one two", "three four"]
    assert [text[token.start : token.end] for token in tokens] == [
        "cmd",
        '""',
        r"one\ two",
        '"three four',
    ]
    assert [token.unclosed_quote for token in tokens] == [None, None, None, '"']


def test_literal_backslash_does_not_hide_a_closing_single_quote():
    text = r"""cmd 'C:\dir\' "say \"hi\"" """
    tokens = scan_tokens(text)

    assert [token.value for token in tokens] == ["cmd", "C:\\dir\\", 'say "hi"']
    assert [text[token.start : token.end] for token in tokens] == [
        "cmd",
        r"'C:\dir\'",
        r'"say \"hi\""',
    ]
    assert all(token.unclosed_quote is None for token in tokens)


def test_scanner_retains_an_escaped_final_double_quote_as_content():
    tokens = scan_tokens(r'cmd "C:\dir\"')

    assert tokens[-1].value == 'C:\\dir"'
    assert tokens[-1].unclosed_quote == '"'


def test_quoted_whitespace_and_escaped_whitespace_stay_in_the_token():
    text = 'cmd "two " three\\ '
    tokens = scan_tokens(text)

    assert [token.value for token in tokens] == ["cmd", "two ", "three "]
    assert tokens[-1].end == len(text)
