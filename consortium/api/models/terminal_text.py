"""Makes text that someone else wrote safe to show on a terminal or write to a log.

Names, descriptions, output and errors can come from an agent or another operator. They
are stored and sent exactly as they were written, so whatever shows them escapes them.
"""

import re

# What a terminal acts on instead of showing, what changes the order in which other
# characters are shown, and halves of surrogate pairs, which cannot be encoded. Tabs, new
# lines and the joiners and marks that some languages and emoji need are kept.
_UNSAFE_CHARACTERS = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)


def escape_text(text: str) -> str:
    """Returns the text with each unsafe character spelled out, such as `\\x1b`.

    Unsafe are control characters other than tabs and new lines, line and paragraph
    separators, characters that reverse the direction of text, and lone surrogates.

    Args:
        text: The text to show.

    Returns:
        The text, which is unchanged if it has no unsafe characters.
    """
    return _UNSAFE_CHARACTERS.sub(lambda match: ascii(match[0])[1:-1], text)


def escape_message(text: str) -> str:
    """Returns the text as a single message or log entry, escaped as by `escape_text`.

    Args:
        text: The message, with any text from someone else in it.

    Returns:
        The message, with every line after the first indented by four spaces, so that
        none can pass for another message.
    """
    return escape_text(text).replace("\n", "\n    ")
