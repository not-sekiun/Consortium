from dataclasses import dataclass

from consortium.client.exceptions.client_interpreter_exceptions import (
    UnclosedQuotesError,
)

TOKEN_WHITESPACE = " \t\n\r"


@dataclass
class TokenizedString:
    tokens: list[str]
    raw_input: str


@dataclass
class Token:
    value: str
    start: int
    end: int
    unclosed_quote: str | None = None


def _is_escapable(next_char: str, quote: str | None) -> bool:
    if quote == "'":
        return False
    if quote == '"':
        return next_char in '\\"'
    return next_char in TOKEN_WHITESPACE or next_char in "\\'\""


def scan_tokens(input_string: str) -> list[Token]:
    # Scan client input into decoded tokens with source spans and quote state.
    #
    # Only space, tab, newline and carriage return separate unquoted tokens;
    # other whitespace, including NBSP, is literal. Single quotes have no escapes.
    # Unquoted backslashes escape separators, either quote or another backslash.
    # Double-quoted backslashes escape only double quotes or backslashes.
    # Other backslashes, including a trailing one, are literal; sequences such
    # as \n and \t never become control characters.
    #
    # Adjacent segments concatenate, and empty quotes still create a token.
    # Outside single quotes, \\ becomes \: single-quote Windows/UNC paths to
    # preserve every backslash. A trailing path backslash can be written as
    # 'C:\dir\' or "C:\dir\\". Unquoted, a literal backslash followed by a literal
    # space requires escaping both, as in C:\dir\\\ x. A literal single quote
    # requires leaving single-quote mode, as in 'it'\''s'.
    #
    # An unfinished quote is retained on the final token for completion;
    # tokenize() rejects it with UnclosedQuotesError.
    tokens = []
    quote = None
    token_start_index = None
    token_buffer = []
    char_index = 0

    while char_index < len(input_string):
        char = input_string[char_index]
        if token_start_index is None and char not in TOKEN_WHITESPACE:
            token_start_index = char_index

        if (
            char == "\\"
            and char_index + 1 < len(input_string)
            and _is_escapable(input_string[char_index + 1], quote)
        ):
            token_buffer.append(input_string[char_index + 1])
            char_index += 2
            continue

        if char in ("'", '"') and quote in (None, char):
            quote = char if quote is None else None
        elif char in TOKEN_WHITESPACE and quote is None:
            if token_start_index is not None:
                tokens.append(
                    Token("".join(token_buffer), token_start_index, char_index)
                )
                token_buffer = []
                token_start_index = None
        else:
            token_buffer.append(char)
        char_index += 1

    if token_start_index is not None:
        tokens.append(
            Token("".join(token_buffer), token_start_index, len(input_string), quote)
        )
    return tokens


def tokenize(input_string: str) -> TokenizedString:
    tokens = scan_tokens(input_string)
    if tokens and tokens[-1].unclosed_quote is not None:
        raise UnclosedQuotesError

    return TokenizedString(
        tokens=[token.value for token in tokens],
        raw_input=input_string,
    )
