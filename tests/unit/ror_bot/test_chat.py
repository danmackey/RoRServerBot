import pytest

from ror_server_bot import RORNET_MAX_PAYLOAD_LENGTH
from ror_server_bot.ror_bot.chat import (
    cut_text,
    MAX_LINE_LENGTH,
    split_chat_message,
)

RED = '#FF0000'
GREEN = '#00ff00'
KICK = '!kick 5 x'
TRUCK = '\N{DELIVERY TRUCK}'


@pytest.mark.parametrize(('text', 'expected'), [
    ('', []),
    ('\n \n', []),
    ('pong', ['pong']),
    (f'{RED}\t3', [f'{RED}\t3']),
    ('two  spaces', ['two  spaces']),
    ('x' * 100, ['x' * 100]),
    ('a\n\nb\n', ['a', '| b']),
    # Cut between words, but not at a hyphen.
    ('x' * 95 + ' semi-truck y', ['x' * 95, '| semi-truck y']),
    # Cut inside a word that is too long for one message.
    ('x' * 250, ['x' * 100, '| ' + 'x' * 100, '| ' + 'x' * 50]),
    (TRUCK * 101, [TRUCK * 100, f'| {TRUCK}']),
    # The color carries over, up to the next one.
    (
        f'{RED}a\nb{GREEN}c\nd',
        [f'{RED}a', f'| {RED}b{GREEN}c', f'| {GREEN}d']
    ),
])
def test_split(text: str, expected: list[str]) -> None:
    assert split_chat_message(text) == expected


def test_long_text_arrives_complete() -> None:
    text = ' '.join(f'word{i:03}' for i in range(63))[:500]
    assert len(text) == 500

    messages = split_chat_message(text)

    assert len(messages) > 1
    assert ' '.join(m.removeprefix('| ') for m in messages) == text


@pytest.mark.parametrize('text', [
    f'Hello\n{KICK}',
    f'Hello\r\n{KICK}',
    f'Hello\n\n \n{KICK}\n{KICK}',
    # Blank text at the start is dropped, so the command is the first part.
    f'\n{KICK}',
    ' ' * 101 + KICK,
    f'{RED}\n{KICK}',
    # Right after a cut between words, and inside a word.
    'x' * MAX_LINE_LENGTH + f' {KICK}',
    'x' * MAX_LINE_LENGTH + KICK,
    ('x' * MAX_LINE_LENGTH + KICK) * 3,
])
def test_player_text_never_starts_a_message(text: str) -> None:
    messages = split_chat_message(text)

    assert KICK in ''.join(messages)
    assert [m for m in messages if m.startswith('!')] == []
    assert all(m.startswith('| ') for m in messages[1:])


@pytest.mark.parametrize('character', ['x', 'é', '€', TRUCK])
@pytest.mark.parametrize('offset', range(4))
def test_cut_text(character: str, offset: int) -> None:
    text = 'x' * offset + character * RORNET_MAX_PAYLOAD_LENGTH

    cut = cut_text(text, RORNET_MAX_PAYLOAD_LENGTH)

    assert text.startswith(cut)
    size = len(cut.encode())
    assert size <= RORNET_MAX_PAYLOAD_LENGTH
    assert size + len(character.encode()) > RORNET_MAX_PAYLOAD_LENGTH
