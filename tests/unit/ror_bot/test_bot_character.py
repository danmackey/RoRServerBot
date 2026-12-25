import asyncio
import contextlib
import time

import pytest

from ror_server_bot.ror_bot.bot_character import BotCharacter
from ror_server_bot.ror_bot.enums import CharacterAnimation, StreamType
from ror_server_bot.ror_bot.models import (
    CharacterPositionStreamData,
    CharacterStreamRegister,
    Vector3,
)
from ror_server_bot.ror_bot.user import Stream

SID = 11
SPAWN = Vector3(1.5, -2.25, 512.125)

type Sent = list[tuple[int, CharacterPositionStreamData]]


@pytest.fixture
def stream() -> Stream:
    return Stream.from_register(CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=0,
        origin_source_id=7,
        origin_stream_id=SID,
        name='default',
        reg_data=b'\x02',
    ))


@pytest.fixture
def sent() -> Sent:
    """The stream data that the character sent"""
    return []


@pytest.fixture
def character(stream: Stream, sent: Sent) -> BotCharacter:
    async def send(sid: int, data: CharacterPositionStreamData) -> None:
        sent.append((sid, data))

    return BotCharacter(stream, send, position=SPAWN, rotation=0.75)


def test_spawn_is_stored_on_the_stream(
    character: BotCharacter,
    stream: Stream,
    sent: Sent
) -> None:
    assert (stream.position, stream.rotation) == (SPAWN, 0.75)
    assert (character.position, character.rotation) == (SPAWN, 0.75)
    assert sent == []


async def test_move_and_rotate(
    character: BotCharacter,
    stream: Stream,
    sent: Sent
) -> None:
    position = Vector3(1, 2, 3)
    await character.move(position)
    await character.rotate(-1.5)

    assert (stream.position, stream.rotation) == (position, -1.5)
    assert [
        (sid, data.position, data.rotation, data.animation_time)
        for sid, data in sent
    ] == [(SID, position, 0.75, 0), (SID, position, -1.5, 0)]
    assert sent[0][1].animation_mode is CharacterAnimation.IDLE_SWAY


@pytest.mark.parametrize('value', [
    float('nan'),
    float('inf'),
    float('-inf'),
    1e300,
    -1e300,
])
async def test_refused_values_are_not_stored(
    character: BotCharacter,
    sent: Sent,
    value: float
) -> None:
    with pytest.raises(ValueError, match=r'Not finite|Too large'):
        await character.move(Vector3(0, value, 0))
    with pytest.raises(ValueError, match=r'Not finite|Too large'):
        await character.rotate(value)

    assert (character.position, character.rotation) == (SPAWN, 0.75)
    assert sent == []


async def test_heartbeat_has_the_measured_time(
    stream: Stream,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    # The clock of the system can change at any time.
    monkeypatch.setattr(time, 'time', lambda: 0.0)
    sent: asyncio.Queue[CharacterPositionStreamData] = asyncio.Queue()

    async def send_slowly(_: int, data: CharacterPositionStreamData) -> None:
        sent.put_nowait(data)
        await asyncio.sleep(0.2)

    character = BotCharacter(stream, send_slowly, position=SPAWN, rotation=0)
    task = asyncio.create_task(character.heartbeat_loop(0.05))
    try:
        async with asyncio.timeout(5):
            first = await sent.get()
            second = await sent.get()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert first.position == SPAWN
    assert first.animation_time >= 0.03
    # The interval, and the time that it took to send the first one.
    assert second.animation_time >= 0.22


async def test_heartbeat_error_reaches_the_caller(stream: Stream) -> None:
    async def fail(_: int, __: CharacterPositionStreamData) -> None:
        raise ConnectionResetError('send')

    character = BotCharacter(stream, fail, position=SPAWN, rotation=0)
    with pytest.raises(ConnectionResetError, match='send'):
        await character.heartbeat_loop(0)
