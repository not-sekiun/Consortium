# Makes text that someone else wrote safe to show on a terminal or write to a log.
#
# Names, descriptions, output and errors can come from an agent or another operator. They
# are stored and sent exactly as they were written, so whatever shows them escapes them.
# The server imports this module, so it uses only the standard library.

import re

# What a terminal acts on instead of showing, what changes the order in which other
# characters are shown, and halves of surrogate pairs, which cannot be encoded. Tabs, new
# lines and the joiners and marks that some languages and emoji need are kept.
_UNSAFE_CHARACTERS = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)


# Spells out each unsafe character, such as `\x1b`.
def escape_text(text: str) -> str:
    return _UNSAFE_CHARACTERS.sub(lambda match: ascii(match[0])[1:-1], text)


# For a single message or log entry: also indents every line after the first, so that none
# can pass for another message.
def escape_message(text: str) -> str:
    return escape_text(text).replace("\n", "\n    ")
