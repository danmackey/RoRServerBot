"""How the reader loop reads messages and handles rejections"""

import asyncio
import logging
import struct

import pytest

from ror_server_bot.ror_bot import RoRClientEvents
from ror_server_bot.ror_bot.enums import MessageType, StreamType
from ror_server_bot.ror_bot.ror_connection import RoRConnection

PLAYER_UID = 8


@pytest.fixture
async def connection() -> RoRConnection:
    """A connection that reads what a test feeds to its reader"""
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host='127.0.0.1',
        port=12000,
    )
    connection._reader = asyncio.StreamReader()
    return connection


def pack_header(message_type: MessageType, size: int) -> bytes:
    """Pack a header from a player"""
    return struct.pack('<IiII', message_type, PLAYER_UID, 0, size)


async def read_until_error(connection: RoRConnection) -> None:
    """Run the reader loop on the data that was fed, then end the stream"""
    connection._reader.feed_eof()
    async with asyncio.timeout(5):
        await connection._RoRConnection__reader_loop()  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ('message_type', 'reason'),
    [
        pytest.param(message_type, reason, id=message_type.name)
        for message_type, reason in (
            (MessageType.SERVER_FULL, 'Server is full'),
            (MessageType.WRONG_PASSWORD, 'Wrong password'),
            (MessageType.WRONG_VERSION, 'Wrong version'),
            (MessageType.WRONG_VERSION_LEGACY, 'Wrong version'),
            (MessageType.BANNED, 'RoR Client is banned'),
            (MessageType.NO_RANK, 'Server requires a ranked user token'),
        )
    ],
)
async def test_rejection_gives_reason(
    connection: RoRConnection,
    message_type: MessageType,
    reason: str,
) -> None:
    # The server sends rejections without a payload.
    connection._reader.feed_data(struct.pack('<IiII', message_type, 0, 0, 0))

    with pytest.raises(ConnectionError, match=f'^{reason}$'):
        await read_until_error(connection)


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(b'', id='between-messages'),
        pytest.param(pack_header(MessageType.CHAT, 5)[:-2], id='in-header'),
        pytest.param(
            pack_header(MessageType.CHAT, 5) + b'hel',
            id='in-payload'
        ),
    ],
)
async def test_closed_connection_raises_connection_error(
    connection: RoRConnection,
    data: bytes,
) -> None:
    connection._reader.feed_data(data)

    with pytest.raises(ConnectionError, match='Server closed the connection'):
        await read_until_error(connection)


async def test_largest_payload_is_accepted(connection: RoRConnection) -> None:
    messages: list[str] = []
    connection.on(RoRClientEvents.CHAT, lambda _, text: messages.append(text))
    connection._reader.feed_data(
        pack_header(MessageType.CHAT, 8192) + b'a' * 8192
    )

    with pytest.raises(ConnectionError, match='Server closed the connection'):
        await read_until_error(connection)

    assert messages == ['a' * 8192]


async def test_oversized_payload_is_not_read(
    connection: RoRConnection
) -> None:
    connection._reader.feed_data(
        pack_header(MessageType.CHAT, 8193) + b'a' * 8193
    )

    with pytest.raises(ConnectionError, match='size=8193 max=8192'):
        await read_until_error(connection)

    assert await connection._reader.read() == b'a' * 8193


async def test_burst_lets_other_tasks_run(connection: RoRConnection) -> None:
    order: list[str] = []

    async def on_chat(_: int, text: str) -> None:
        order.append(f'async {text}')

    connection.on(RoRClientEvents.CHAT, on_chat)
    connection.on(
        RoRClientEvents.CHAT,
        lambda _, text: order.append(f'sync {text}')
    )
    for text in (b'1', b'2'):
        connection._reader.feed_data(pack_header(MessageType.CHAT, 1) + text)

    with pytest.raises(ConnectionError, match='Server closed the connection'):
        await read_until_error(connection)

    assert order == ['sync 1', 'async 1', 'sync 2', 'async 2']


async def test_burst_is_read_without_pauses(
    connection: RoRConnection
) -> None:
    message = pack_header(MessageType.CHAT, 1) + b'a'
    connection._reader.feed_data(message * 200)

    # Even a pause of 10 ms after each message would take 2 seconds.
    async with asyncio.timeout(1):
        with pytest.raises(ConnectionError, match='Server closed'):
            await read_until_error(connection)


async def test_failed_reply_ends_connection(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(_: object) -> None:
        raise ConnectionResetError('Connection lost')

    monkeypatch.setattr(connection, '_send', fail)
    connection.add_user(
        connection._user_info.model_copy(update={'unique_id': PLAYER_UID})
    )
    # The bot replies to the registration of an actor.
    payload = struct.pack(
        '<iiii128s128s',
        StreamType.ACTOR,
        0,
        PLAYER_UID,
        12,
        b'agorao.truck',
        b''
    )
    connection._reader.feed_data(
        pack_header(MessageType.STREAM_REGISTER, len(payload)) + payload
    )

    with pytest.raises(ConnectionResetError, match='Connection lost'):
        await read_until_error(connection)


@pytest.mark.parametrize(('message_type', 'level', 'reason'), [
    pytest.param(9999, logging.WARNING, 'unknown', id='unknown'),
    pytest.param(
        MessageType.SERVER_VERSION,
        logging.DEBUG,
        'unhandled',
        id='unhandled'
    ),
])
async def test_packet_without_handler_is_logged(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture,
    message_type: int,
    level: int,
    reason: str,
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')
    connection._reader.feed_data(
        struct.pack('<IiII', message_type, PLAYER_UID, 3, 2) + b'hi'
    )

    with pytest.raises(ConnectionError, match='Server closed the connection'):
        await read_until_error(connection)

    assert [
        (record.levelno, record.message) for record in caplog.records
        if record.message.startswith('[PCKT]')
    ] == [(
        level,
        f'[PCKT] Skipped {reason} type={int(message_type)} uid=8 sid=3 size=2'
    )]
