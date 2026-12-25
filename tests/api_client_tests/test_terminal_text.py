import pytest

from consortium.api.models.terminal_text import escape_message, escape_text


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("a\x1b]52;c;YQ==\x07\x1b[2J", r"a\x1b]52;c;YQ==\x07\x1b[2J"),
        ("a\x9b2J\x7f\r\x00", r"a\x9b2J\x7f\r\x00"),
        ("a\x85b\u2028c\u2029d", r"a\x85b\u2028c\u2029d"),
        ("annual\u202efdp.exe", r"annual\u202efdp.exe"),
        ("\u202a\u202b\u202c\u202d", r"\u202a\u202b\u202c\u202d"),
        ("\u2066\u2067\u2068\u2069", r"\u2066\u2067\u2068\u2069"),
        ("a\ud800b\udfff", r"a\ud800b\udfff"),
    ],
)
def test_characters_a_terminal_acts_on_are_spelled_out(text, shown):
    assert escape_text(text) == shown
    # What is escaped twice, by a value and by the output it goes to, stays the same.
    assert escape_text(shown) == shown


@pytest.mark.parametrize(
    "text",
    [
        "a\tb\nc \\x1b [red] {name}",
        "\u4f60\u597d\u3000\u4e16\u754c",  # Chinese, with a wide space
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # Persian, with a non-joiner
        "\u05e9\u05dc\u05d5\u05dd\u200f!",  # Hebrew, with a right-to-left mark
        "\u0915\u094d\u200d\u0937",  # Hindi, with a joiner
        "\u0e2a\u200b\u0e27",  # Thai, with a zero width space
        "\U0001f468\u200d\U0001f469\u200d\U0001f467\ufe0f",  # A family emoji
        "Ro\u0308d",
    ],
)
def test_ordinary_text_is_unchanged(text):
    assert escape_text(text) == text


def test_no_line_of_a_message_can_pass_for_another_message():
    forged = "[+] Deleted listener"
    shown = escape_message(f"New agent 'a\r\n{forged}\x85{forged}\u2028{forged}\n\n'")

    first, *others = shown.splitlines()
    assert first.startswith("New agent")
    assert len(others) == 3
    assert all(line.startswith("    ") for line in others)
    assert forged in shown
