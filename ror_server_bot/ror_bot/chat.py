"""Fits text into chat messages that the game can show."""

import re
import textwrap

MAX_LINE_LENGTH = 100
"""The most characters of text in one chat message. The game doesn't wrap
long lines, so the end of a longer one can be outside the window."""

CONTINUATION_MARKER = '| '
"""Starts every message after the first."""

_COLOR_REGEX = re.compile(r'#[0-9a-fA-F]{6}')


def cut_text(text: str, max_bytes: int) -> str:
    """Cut a text after the last whole character that fits.

    :param text: The text to cut.
    :param max_bytes: The most bytes that the result can have in UTF-8.
    :return: The start of the text, or all of it if it fits.
    """
    return text.encode()[:max_bytes].decode(errors='ignore')


def split_chat_message(text: str) -> list[str]:
    """Split a text into chat messages, at newlines and between words. A
    word is only cut if it's longer than a message. Blank lines and the
    whitespace at a cut are dropped.

    The server runs a message that starts with `!` as a command, so a
    player's text must never come first. Only the first message starts with
    the text itself. The others start with `CONTINUATION_MARKER`, and then
    the color that the text had, because the game resets it.

    :param text: The text to split. It must not start with text from a
    player.
    :return: The messages.
    """
    parts = [
        part
        for line in text.split('\n')
        for part in textwrap.wrap(
            line,
            MAX_LINE_LENGTH,
            expand_tabs=False,
            replace_whitespace=False,
            break_on_hyphens=False,
        )
    ]

    messages: list[str] = []
    color = ''
    for part in parts:
        # If blank text was dropped before it, the first part isn't the
        # start of the text and can be from a player.
        is_start = not messages and text.startswith(part)
        messages.append(
            part if is_start else f'{CONTINUATION_MARKER}{color}{part}'
        )
        if colors := _COLOR_REGEX.findall(part):
            color = colors[-1]

    return messages
