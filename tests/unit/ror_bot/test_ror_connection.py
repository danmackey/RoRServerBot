"""How the connection handles the packets that it reads"""

import asyncio
import logging
import struct
from unittest.mock import Mock

import pytest

from ror_server_bot.ror_bot.enums import (
    CharacterCommand,
    MessageType,
    StreamType,
)
from ror_server_bot.ror_bot.models import ChatStreamRegister, Packet
from ror_server_bot.ror_bot.ror_connection import RoRConnection
from ror_server_bot.ror_bot.ror_transport import RoRTransport
from ror_server_bot.ror_bot.user import (
    MAX_STREAMS_PER_USER,
    StreamNotFoundError,
    TooManyStreamsError,
)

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
    connection._transport = RoRTransport(
        asyncio.StreamReader(),
        Mock(spec=asyncio.StreamWriter)
    )
    return connection


@pytest.mark.parametrize(
    ('secret', 'sent'),
    [
        # The published SHA-1 test vectors.
        pytest.param(
            'abc',
            b'A9993E364706816ABA3E25717850C26C9CD0D89D',
            id='text'
        ),
        pytest.param(
            '',
            b'DA39A3EE5E6B4B0D3255BFEF95601890AFD80709',
            id='empty'
        ),
    ]
)
async def test_secrets_are_sent_as_sha1_hex(secret: str, sent: bytes) -> None:
    connection = RoRConnection(
        username='bot',
        user_token=secret,
        password=secret,
        host='127.0.0.1',
        port=12000,
    )

    payload = connection._requested_user_info.pack()

    # Four 4-byte numbers and the username come before the token.
    assert payload[56:96] == sent
    assert payload[96:136] == sent


def pack_header(
    message_type: MessageType,
    size: int,
    stream_id: int = 0
) -> bytes:
    """Pack a header from a player"""
    return struct.pack('<IiII', message_type, PLAYER_UID, stream_id, size)


async def read_until_error(connection: RoRConnection) -> None:
    """Run the reader loop on the data that was fed, then end the stream"""
    connection._transport._reader.feed_eof()
    async with asyncio.timeout(5):
        await connection._reader_loop()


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
    connection._transport._reader.feed_data(
        struct.pack('<IiII', message_type, 0, 0, 0)
    )

    with pytest.raises(ConnectionError, match=f'^{reason}$'):
        await read_until_error(connection)


async def test_user_count_before_connecting(connection: RoRConnection) -> None:
    assert connection.user_count == 0


async def test_user_count_leaves_out_only_the_bot(
    connection: RoRConnection
) -> None:
    # The bot itself isn't there yet.
    connection.users.add(
        connection._requested_user_info.model_copy(
            update={'unique_id': PLAYER_UID}
        )
    )
    assert connection.user_count == 1


async def test_failed_reply_ends_connection(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(_: object) -> None:
        raise ConnectionResetError('Connection lost')

    monkeypatch.setattr(connection._transport, 'send', fail)
    connection.users.add(
        connection._requested_user_info.model_copy(
            update={'unique_id': PLAYER_UID}
        )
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
    connection._transport._reader.feed_data(
        pack_header(MessageType.STREAM_REGISTER, len(payload), 12) + payload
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
    connection._transport._reader.feed_data(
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


async def test_join_logs_username(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, 'ror_server_bot')
    payload = connection._requested_user_info.model_copy(update={
        'unique_id': PLAYER_UID,
        'username': 'Player\nfake line',
        'client_name': 'RoR',
    }).pack()
    connection._transport._reader.feed_data(
        pack_header(MessageType.USER_JOIN, len(payload)) + payload
    )

    with pytest.raises(ConnectionError, match='Server closed the connection'):
        await read_until_error(connection)

    assert (
        r"User 'Player\nfake line' with uid 8 joined the server"
    ) in caplog.messages


def make_chat_stream(name: str = 'chat') -> ChatStreamRegister:
    """Make a registration, which gets its ids when the bot sends it"""
    return ChatStreamRegister(
        type=StreamType.CHAT,
        status=0,
        origin_source_id=0,
        origin_stream_id=0,
        name=name,
        reg_data='',
    )


async def test_streams_registered_together_get_different_ids(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    can_send = asyncio.Event()

    async def send(_: object) -> None:
        await can_send.wait()

    monkeypatch.setattr(connection._transport, 'send', send)
    connection.users.add(connection._requested_user_info)
    streams = [make_chat_stream(name) for name in ('first', 'second')]

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        registrations = [
            tasks.create_task(connection.register_stream(stream))
            for stream in streams
        ]
        await asyncio.sleep(0)
        can_send.set()

    assert [task.result() for task in registrations] == [10, 11]
    assert [stream.origin_stream_id for stream in streams] == [10, 11]
    user = connection.users[connection.unique_id]
    assert [user.get_stream(sid).register for sid in (10, 11)] == streams


async def test_refused_registration_is_not_sent(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    can_send = asyncio.Event()
    sent: list[int] = []

    async def send(packet: Packet) -> None:
        sent.append(packet.stream_id)
        await can_send.wait()

    monkeypatch.setattr(connection._transport, 'send', send)
    connection.users.add(connection._requested_user_info)

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        registrations = [
            tasks.create_task(connection.register_stream(make_chat_stream()))
            for _ in range(MAX_STREAMS_PER_USER)
        ]
        await asyncio.sleep(0)

        # The others count, although they are still being sent.
        with pytest.raises(TooManyStreamsError):
            await connection.register_stream(make_chat_stream())
        can_send.set()

    sids = [task.result() for task in registrations]
    assert sent == sids
    assert connection.users[connection.unique_id].stream_ids == sids


async def test_unregistering_frees_the_stream(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[int, int]] = []

    async def send(packet: Packet) -> None:
        sent.append((packet.type, packet.stream_id))

    monkeypatch.setattr(connection._transport, 'send', send)
    connection.users.add(connection._requested_user_info)
    kept, removed = [
        await connection.register_stream(make_chat_stream())
        for _ in range(2)
    ]
    sent.clear()

    await connection.unregister_stream(removed)

    assert connection.users[connection.unique_id].stream_ids == [kept]
    with pytest.raises(StreamNotFoundError):
        await connection.unregister_stream(removed)
    assert sent == [(MessageType.STREAM_UNREGISTER, removed)]


async def add_player_with_character(connection: RoRConnection) -> None:
    """Add a player whose character is stream 3"""
    connection.users.add(
        connection._requested_user_info.model_copy(
            update={'unique_id': PLAYER_UID}
        )
    )
    await connection._handle_packet(Packet(
        MessageType.STREAM_REGISTER,
        PLAYER_UID,
        3,
        struct.pack(
            '<iiii128s128s',
            StreamType.CHARACTER,
            0,
            PLAYER_UID,
            3,
            b'default',
            b'\x02'
        )
    ))


@pytest.mark.parametrize(('payload', 'reason'), [
    pytest.param(b'x', 'unpack requires', id='struct error'),
    pytest.param(
        struct.pack('<i', 99),
        '99 is not a valid CharacterCommand',
        id='value error'
    ),
    pytest.param(
        struct.pack(
            '<i5f10s',
            CharacterCommand.POSITION,
            0, 0, 0, 0, 0,
            b'No_mode'
        ),
        'animation_mode: Input should be',
        id='validation error'
    ),
])
async def test_unreadable_packets_write_few_lines(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture,
    payload: bytes,
    reason: str,
) -> None:
    await add_player_with_character(connection)
    packet = Packet(MessageType.STREAM_DATA, PLAYER_UID, 3, payload)

    for _ in range(1000):
        await connection._handle_packet(packet)
    connection._unreadable_packets.close()

    assert reason in caplog.messages[0]
    # A slow run can have more than one interval.
    assert 2 <= len(caplog.records) <= 10
    for record in caplog.records:
        assert record.levelno == logging.WARNING
        assert record.exc_info is None
        assert '\n' not in record.message


async def test_other_errors_are_logged_with_a_traceback(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await add_player_with_character(connection)
    monkeypatch.setattr(
        'ror_server_bot.ror_bot.ror_connection.stream_data_factory',
        Mock(side_effect=TypeError('A bug'))
    )

    await connection._handle_packet(
        Packet(MessageType.STREAM_DATA, PLAYER_UID, 3, b'')
    )

    record, = caplog.records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
