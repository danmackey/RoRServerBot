import asyncio
import contextlib
import logging
import struct
import time
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from ror_server_bot import RORNET_MAX_PAYLOAD_LENGTH
from ror_server_bot.ror_bot import ror_connection
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    AuthStatus,
    MessageType,
    StreamType,
)
from ror_server_bot.ror_bot.events import (
    ChatEvent,
    Event,
    FrameStepEvent,
    GameCmdEvent,
    NetQualityEvent,
    PrivateChatEvent,
    StreamDataEvent,
    StreamRegisterEvent,
    StreamRegisterResultEvent,
    StreamUnregisterEvent,
    UserInfoEvent,
    UserJoinEvent,
    UserLeaveEvent,
)
from ror_server_bot.ror_bot.models import (
    ActorStreamData,
    ActorStreamRegister,
    CharacterAttachStreamData,
    CharacterDetachStreamData,
    CharacterPositionStreamData,
    Packet,
    stream_register_factory,
    StreamRegister,
    UserInfo,
    Vector3,
)
from ror_server_bot.ror_bot.ror_connection import (
    ConnectionRejectedError,
    hash_secret,
    RoRConnection,
    SERVER_UID,
)
from ror_server_bot.ror_bot.ror_transport import RoRTransport
from ror_server_bot.ror_bot.user import (
    MAX_STREAMS_PER_USER,
    Stream,
    StreamNotFoundError,
)
from tests.integration.fake_server import (
    BOT_UID,
    connected,
    FakeRoRServer,
    Frame,
)

PLAYER_UID = 8
DRIVER_UID = 9
CHARACTER_SID = 11


def pack_stream(
    stream_type: int,
    name: str,
    uid: int = PLAYER_UID,
    sid: int = 12
) -> bytes:
    """Pack a stream registration with an empty data buffer

    A lone surrogate in the name stands for a byte that isn't UTF-8.
    """
    return struct.pack(
        '<iiii128s128s',
        stream_type,
        1,
        uid,
        sid,
        name.encode(errors='surrogateescape'),
        b''
    )


def make_user_info(uid: int) -> bytes:
    """Pack the user info of a player, as the server sends it"""
    return UserInfo(
        unique_id=uid,
        auth_status=AuthStatus.NONE,
        username='player',
        user_token='',
        server_password='',
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    ).pack()


async def send_player(
    server: FakeRoRServer,
    uid: int = PLAYER_UID
) -> None:
    """Add a player with a character stream"""
    await server.send(
        Frame(MessageType.USER_INFO, make_user_info(uid), uid)
    )
    await server.send(Frame(
        MessageType.STREAM_REGISTER,
        pack_stream(StreamType.CHARACTER, 'default', uid, CHARACTER_SID),
        uid,
        CHARACTER_SID
    ))


def make_walk(x: float) -> Frame:
    """Make the character position of a player on foot"""
    data = struct.pack('<i3fff10s', 1, x, 0.0, 0.0, 0.75, 0.0, b'Walk')
    return Frame(MessageType.STREAM_DATA, data, PLAYER_UID, CHARACTER_SID)


def make_attach(uid: int, sid: int) -> Frame:
    """Make the message of a player who gets into a vehicle"""
    data = struct.pack('<iiii', 2, uid, sid, 0)
    return Frame(MessageType.STREAM_DATA, data, PLAYER_UID, CHARACTER_SID)


DETACH = Frame(
    MessageType.STREAM_DATA,
    struct.pack('<i', 3),
    PLAYER_UID,
    CHARACTER_SID
)


def make_spawn(uid: int, sid: int) -> Frame:
    """Make the registration of a truck"""
    data = pack_stream(StreamType.ACTOR, 'agorao.truck', uid, sid)
    return Frame(MessageType.STREAM_REGISTER, data, uid, sid)


def make_drive(uid: int, sid: int, x: float) -> Frame:
    """Make the data of a truck"""
    data = pack_truck(x)
    return Frame(MessageType.STREAM_DATA, data, uid, sid)


def pack_truck(x: float) -> bytes:
    return struct.pack(
        '<ifffifffII3f',
        *(1, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0, 0, x, 0.0, 0.0)
    )


async def expect_chat(
    server: FakeRoRServer,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    """Check that the bot still handles a chat message"""
    await server.send(Frame(MessageType.CHAT, b'hello', PLAYER_UID))
    chat = await asyncio.wait_for(chats.get(), timeout=5)
    assert chat == (PLAYER_UID, 'hello')


def get_problems(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Get the warnings and errors that the bot logged"""
    return [
        record.message for record in caplog.records
        if record.levelno >= logging.WARNING
    ]


def get_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Get what the bot logged at `ERROR`"""
    return [
        record.message for record in caplog.records
        if record.levelno == logging.ERROR
    ]


def bot_tasks() -> set[asyncio.Task]:
    """The running tasks, without the test and the fake server's own

    On Windows, the event loop has a task for the server's next connection.
    """
    return {
        task for task in asyncio.all_tasks() - {asyncio.current_task()}
        if not any(
            name in repr(task.get_coro())
            for name in ('FakeRoRServer', 'IocpProactor')
        )
    }


def stall_send(
    monkeypatch: pytest.MonkeyPatch,
    request_type: MessageType,
    send_timeout: float = 5
) -> None:
    """Send a request, but let the wait for the write buffer never end"""
    send = RoRTransport.send

    async def drain() -> None:
        await asyncio.sleep(60)

    async def send_stalled(self: RoRTransport, packet: Packet) -> None:
        if packet.type == request_type:
            self._send_timeout = send_timeout
            monkeypatch.setattr(self._writer, 'drain', drain)
        await send(self, packet)

    monkeypatch.setattr(RoRTransport, 'send', send_stalled)


@pytest.fixture
def connection(server: FakeRoRServer) -> RoRConnection:
    """A connection to the fake server that has not been opened"""
    return RoRConnection(
        username='bot',
        user_token='',
        password='',
        host=server.host,
        port=server.port,
    )


@pytest.fixture
def chats(connection: RoRConnection) -> asyncio.Queue[tuple[int, str]]:
    """The user id and message of each `CHAT` event"""
    queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()

    def on_chat(event: ChatEvent) -> None:
        queue.put_nowait((event.uid, event.message))

    connection.on(ChatEvent, on_chat)
    return queue


async def test_event_reaches_async_listener(
    connection: RoRConnection
) -> None:
    received: asyncio.Future[str] = asyncio.Future()

    async def on_chat(event: ChatEvent) -> None:
        received.set_result(event.message)

    connection.on(ChatEvent, on_chat)
    connection._emit(ChatEvent(PLAYER_UID, 'hello'))

    assert await asyncio.wait_for(received, timeout=1) == 'hello'


async def test_event_reaches_decorated_listener(
    connection: RoRConnection
) -> None:
    received: asyncio.Future[str] = asyncio.Future()

    @connection.on(ChatEvent)
    async def on_chat(event: ChatEvent) -> None:
        received.set_result(event.message)

    connection._emit(ChatEvent(PLAYER_UID, 'hello'))

    assert await asyncio.wait_for(received, timeout=1) == 'hello'

    # A listener can remove itself by its decorated name.
    connection.remove_listener(ChatEvent, on_chat)


async def test_connect_registers_streams(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    async with connected(connection):
        assert connection.is_connected
        assert connection.unique_id == BOT_UID

        hello = await server.receive(MessageType.HELLO)
        assert hello.payload == b'RoRnet_2.45'

        frames = [
            await server.receive(MessageType.STREAM_REGISTER)
            for _ in range(2)
        ]
        streams = [stream_register_factory(frame.payload) for frame in frames]
        assert [stream.type for stream in streams] == [
            StreamType.CHAT,
            StreamType.CHARACTER,
        ]
        assert [(frame.source, frame.stream_id) for frame in frames] == [
            (BOT_UID, connection.chat_sid),
            (BOT_UID, connection.character_sid),
        ]


@pytest.mark.parametrize(('attribute', 'request_type'), [
    ('hello_reply', MessageType.HELLO),
    ('user_info_reply', MessageType.USER_INFO),
])
async def test_silent_server_times_out(
    server: FakeRoRServer,
    attribute: str,
    request_type: MessageType
) -> None:
    setattr(server, attribute, None)
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host=server.host,
        port=server.port,
        handshake_timeout=0.2,
    )

    async with asyncio.timeout(2):
        with pytest.raises(
            ConnectionError,
            match=f'did not reply to {request_type.name} within 0.2 seconds'
        ) as exc_info:
            await connection.__aenter__()

    # The server might answer next time, so this isn't a rejection.
    assert not isinstance(exc_info.value, ConnectionRejectedError)
    assert not connection.is_connected


@pytest.mark.parametrize('attribute', ['hello_reply', 'user_info_reply'])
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
async def test_rejection_reaches_caller(
    server: FakeRoRServer,
    connection: RoRConnection,
    *,
    attribute: str,
    message_type: MessageType,
    reason: str,
    caplog: pytest.LogCaptureFixture
) -> None:
    setattr(server, attribute, Frame(message_type))

    # Shorter than the handshake's own timeout.
    async with asyncio.timeout(2):
        with pytest.raises(ConnectionRejectedError, match=f'^{reason}$'):
            await connection.__aenter__()

    assert not connection.is_connected
    assert get_errors(caplog) == [
        f'Rejected by {connection.address}: {reason}'
    ]


@pytest.mark.parametrize('attribute', ['hello_reply', 'user_info_reply'])
async def test_rejection_then_close_does_not_cancel_caller(
    server: FakeRoRServer,
    connection: RoRConnection,
    attribute: str
) -> None:
    setattr(server, attribute, Frame(MessageType.WRONG_VERSION))

    with pytest.raises(ConnectionRejectedError, match='Wrong version'):
        await connection.__aenter__()

    await server.stop()
    # Give the reader time to notice that the connection closed.
    await asyncio.sleep(0.2)


@pytest.mark.parametrize('request_type', [
    MessageType.HELLO,
    MessageType.USER_INFO,
])
async def test_rejection_right_after_reply_reaches_caller(
    server: FakeRoRServer,
    connection: RoRConnection,
    request_type: MessageType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    send = RoRTransport.send

    # The handshake can't see that its reply is there while it still sends.
    async def send_slowly(self: RoRTransport, packet: Packet) -> None:
        await send(self, packet)
        if packet.type == request_type:
            await asyncio.sleep(60)

    monkeypatch.setattr(RoRTransport, 'send', send_slowly)
    server.follow_ups[request_type] = Frame(MessageType.BANNED)

    # A lost rejection would end in the handshake's own timeout, which isn't
    # a rejection.
    with pytest.raises(ConnectionRejectedError, match='RoR Client is banned'):
        await connection.__aenter__()

    assert not connection.is_connected
    assert get_errors(caplog) == [
        f'Rejected by {connection.address}: RoR Client is banned'
    ]


@pytest.mark.parametrize(('attribute', 'request_type'), [
    ('hello_reply', MessageType.HELLO),
    ('user_info_reply', MessageType.USER_INFO),
])
async def test_rejection_during_stalled_send_reaches_caller(
    server: FakeRoRServer,
    connection: RoRConnection,
    *,
    attribute: str,
    request_type: MessageType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    stall_send(monkeypatch, request_type)
    setattr(server, attribute, Frame(MessageType.BANNED))

    # Shorter than the time limits of the handshake and the send.
    async with asyncio.timeout(2):
        with pytest.raises(
            ConnectionRejectedError,
            match='RoR Client is banned'
        ):
            await connection.__aenter__()

    task = asyncio.current_task()
    assert task is not None
    # The caller isn't left with a cancellation.
    assert task.cancelling() == 0
    assert not bot_tasks()
    assert not connection.is_connected
    assert get_errors(caplog) == [
        f'Rejected by {connection.address}: RoR Client is banned'
    ]


@pytest.mark.parametrize(('attribute', 'request_type'), [
    ('hello_reply', MessageType.HELLO),
    ('user_info_reply', MessageType.USER_INFO),
])
@pytest.mark.parametrize(('handshake_timeout', 'send_timeout', 'reason'), [
    pytest.param(0.2, 5, 'did not reply to', id='handshake-limit'),
    pytest.param(5, 0.2, 'did not read a message', id='send-limit'),
])
async def test_stalled_send_is_not_a_rejection(
    server: FakeRoRServer,
    connection: RoRConnection,
    *,
    attribute: str,
    request_type: MessageType,
    handshake_timeout: float,
    send_timeout: float,
    reason: str,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    stall_send(monkeypatch, request_type, send_timeout)
    setattr(server, attribute, None)
    connection._handshake_timeout = handshake_timeout

    async with asyncio.timeout(2):
        with pytest.raises(ConnectionError, match=reason) as exc_info:
            await connection.__aenter__()

    assert not isinstance(exc_info.value, ConnectionRejectedError)
    assert not connection.is_connected


async def test_rejection_after_handshake_ends_connection(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.RaisesGroup(
        pytest.RaisesExc(ConnectionRejectedError, match='RoR Client is banned')
    ):
        async with connected(connection):
            await server.send(Frame(MessageType.BANNED))
            await asyncio.sleep(5)

    assert get_errors(caplog) == [
        f'Rejected by {connection.address}: RoR Client is banned'
    ]


async def test_secrets_are_not_logged(
    server: FakeRoRServer,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bot_token = 'BOT-TOKEN'  # noqa: S105
    player_token = 'PLAYER-TOKEN'  # noqa: S105
    password_hash = hash_secret('made-up')
    token_hash = hash_secret(bot_token)
    connection = RoRConnection(
        username='bot',
        user_token=bot_token,
        password='made-up',  # noqa: S106
        host=server.host,
        port=server.port,
    )
    left: asyncio.Future[int] = asyncio.Future()
    connection.on(
        UserLeaveEvent,
        lambda event: left.set_result(event.uid)
    )
    player = UserInfo(
        unique_id=PLAYER_UID,
        auth_status=AuthStatus.NONE,
        username='player',
        user_token=player_token,
        server_password=password_hash,
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    ).pack()

    async with connected(connection):
        # The bot still sends the secrets themselves.
        sent = UserInfo.from_bytes(
            (await server.receive(MessageType.USER_INFO)).payload
        )
        assert sent.user_token == token_hash
        assert sent.server_password == password_hash

        await server.send(Frame(MessageType.USER_JOIN, player, PLAYER_UID))
        await server.send(Frame(MessageType.USER_INFO, player, PLAYER_UID))
        # One byte is missing, so parsing fails.
        await server.send(
            Frame(MessageType.USER_INFO, player[:-1], PLAYER_UID)
        )
        await server.send(Frame(MessageType.USER_LEAVE, b'bye', PLAYER_UID))
        assert await asyncio.wait_for(left, timeout=5) == PLAYER_UID

    # `text` includes the tracebacks.
    for secret in (bot_token, token_hash, player_token, password_hash):
        assert secret not in caplog.text
    for step in ('Sending User Info', 'Received User Info', 'Added', 'Updated',
                 'Deleted', 'Skipped'):
        assert step in caplog.text
    assert "user_token='<redacted>'" in caplog.text


async def test_default_handshake_timeout(connection: RoRConnection) -> None:
    assert connection._handshake_timeout == 5


async def test_chat_packet_emits_event(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    async with connected(connection):
        await server.send(Frame(MessageType.CHAT, b'hello', PLAYER_UID))

        chat = await asyncio.wait_for(chats.get(), timeout=5)
        assert chat == (PLAYER_UID, 'hello')


async def test_server_chat_emits_event(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    async with connected(connection):
        await server.send(Frame(MessageType.CHAT, b'hello', source=-1))

        chat = await asyncio.wait_for(chats.get(), timeout=5)
        assert chat == (SERVER_UID, 'hello')


@pytest.mark.parametrize(('message_type', 'event_type'), [
    pytest.param(MessageType.CHAT, ChatEvent, id='chat'),
    pytest.param(
        MessageType.PRIVATE_CHAT,
        PrivateChatEvent,
        id='private-chat'
    ),
    pytest.param(MessageType.GAME_CMD, GameCmdEvent, id='game-cmd'),
])
@pytest.mark.parametrize(('payload', 'expected'), [
    pytest.param(b'hi\x00\xff', 'hi', id='ends-at-first-null'),
    pytest.param(b'h\xffi', 'h\ufffdi', id='not-utf-8'),
])
async def test_text_payload(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture,
    *,
    message_type: MessageType,
    event_type: type[ChatEvent | PrivateChatEvent | GameCmdEvent],
    payload: bytes,
    expected: str
) -> None:
    received: asyncio.Queue[tuple[int, str]] = asyncio.Queue()

    def on_text(event: ChatEvent | PrivateChatEvent | GameCmdEvent) -> None:
        text = (
            event.command if isinstance(event, GameCmdEvent)
            else event.message
        )
        received.put_nowait((event.uid, text))

    connection.on(event_type, on_text)

    async with connected(connection):
        await server.send(Frame(message_type, payload, PLAYER_UID))

        text = await asyncio.wait_for(received.get(), timeout=5)
        assert text == (PLAYER_UID, expected)
        assert get_problems(caplog) == []


@pytest.mark.parametrize(('message', 'sent'), [
    pytest.param('hello', 'hello', id='short'),
    pytest.param('é' * 4000, 'é' * 4000, id='exact-fit'),
    pytest.param('a' + 'é' * 4000, 'a' + 'é' * 3999, id='2-byte'),
    pytest.param('€' * 2667, '€' * 2666, id='3-byte'),
    pytest.param(
        'a' + '\U0001f600' * 2000,
        'a' + '\U0001f600' * 1999,
        id='4-byte'
    ),
])
async def test_private_chat_payload(
    server: FakeRoRServer,
    connection: RoRConnection,
    message: str,
    sent: str
) -> None:
    async with connected(connection):
        await connection.send_private_chat(PLAYER_UID, message)

        frame = await server.receive(MessageType.PRIVATE_CHAT)
        assert len(frame.payload) == 8004
        assert frame.payload == struct.pack(
            '<I8000s',
            PLAYER_UID,
            sent.encode()
        )


async def test_net_quality_is_signed(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    received: asyncio.Future[int] = asyncio.Future()
    connection.on(
        NetQualityEvent,
        lambda event: received.set_result(event.net_quality)
    )

    async with connected(connection):
        payload = struct.pack('<i', -1)
        await server.send(Frame(MessageType.NET_QUALITY, payload, source=-1))

        assert await asyncio.wait_for(received, timeout=5) == -1


async def test_heartbeat(server: FakeRoRServer) -> None:
    position = Vector3(x=1.5, y=-2.25, z=512.125)
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host=server.host,
        port=server.port,
        heartbeat_interval=0.1,
        spawn_position=position,
        spawn_rotation=0.75,
    )

    start_time = time.monotonic()
    animation_time = 0.0

    async with connected(connection):
        for _ in range(5):
            frame = await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
            assert frame.source == BOT_UID
            assert frame.stream_id == connection.character_sid
            data = CharacterPositionStreamData.from_bytes(frame.payload)
            assert data.position == position
            assert data.rotation == 0.75
            animation_time += data.animation_time

        # Together, the heartbeats cover the time since the loop started.
        # A sleep can end slightly early.
        elapsed = time.monotonic() - start_time
        assert 0.4 <= animation_time <= elapsed + 0.05
        # Spawning isn't walking.
        assert connection.users[BOT_UID].stats.meters_walked == 0


async def test_bot_returns_to_the_spawn_when_it_reconnects(
    server: FakeRoRServer
) -> None:
    position = Vector3(x=1.5, y=-2.25, z=512.125)
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host=server.host,
        port=server.port,
        # Too long for a heartbeat on the first connection.
        heartbeat_interval=60,
        spawn_position=position,
        spawn_rotation=0.75,
    )

    async def receive() -> CharacterPositionStreamData:
        frame = await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        return CharacterPositionStreamData.from_bytes(frame.payload)

    moved = Vector3(x=1, y=2, z=3)
    async with connected(connection):
        await connection.move_bot(moved)
        await connection.rotate_bot(0)
        assert (await receive()).position == moved
        assert (await receive()).rotation == 0

    connection._heartbeat_interval = 0.1
    async with connected(connection):
        heartbeat = await receive()
        assert heartbeat.position == position
        assert heartbeat.rotation == 0.75


async def test_bot_starts_at_the_origin_by_default(
    connection: RoRConnection
) -> None:
    async with connected(connection):
        assert connection.character.position == Vector3()
        assert connection.character.rotation == 0


async def test_late_frame_step_has_the_full_delay(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    deltas: list[float] = []
    is_done = asyncio.Event()

    def on_frame_step(event: FrameStepEvent) -> None:
        deltas.append(event.delta)
        if len(deltas) == 2:
            # Holds up the event loop, so that the next step is late.
            time.sleep(0.3)
        elif len(deltas) == 6:
            is_done.set()

    # The clock of the system can change at any time.
    monkeypatch.setattr(time, 'time', lambda: 0.0)
    connection.on(FrameStepEvent, on_frame_step)
    start_time = time.monotonic()
    async with connected(connection):
        await is_done.wait()
        elapsed = time.monotonic() - start_time

    assert deltas[2] >= 0.29
    # The interval is 0.05 seconds, but a sleep can end slightly early.
    assert min(deltas) >= 0.03
    # No time is counted twice.
    assert sum(deltas[:6]) <= elapsed + 0.05


async def test_frame_step_error_reaches_the_caller(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: Event) -> None:
        raise ValueError('step')

    monkeypatch.setattr(connection, '_emit', fail)
    with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match='^step$')):
        async with connected(connection):
            await asyncio.sleep(5)

    assert not bot_tasks()


async def test_own_registrations_keep_position_and_rotation(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    position = Vector3(x=1.5, y=-2.25, z=512.125)
    events: list[int] = []
    connection.on(
        StreamRegisterEvent,
        lambda event: events.append(event.uid)
    )

    async with connected(connection):
        bot = connection.users[BOT_UID]
        streams = [bot.get_stream(sid) for sid in bot.stream_ids]
        # The first stream data makes the server send the registrations back.
        await connection.move_bot(position)
        await connection.rotate_bot(0.75)
        await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        await expect_chat(server, chats)

        assert connection.character.position == position
        assert connection.character.rotation == 0.75
        # Moving the bot isn't walking.
        assert bot.stats.meters_walked == 0
        for stream in streams:
            sid = stream.register.origin_stream_id
            assert bot.get_stream(sid) is stream
        assert events == []


async def test_leaving_sends_user_leave(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    async with connected(connection):
        pass

    leave = await server.receive(MessageType.USER_LEAVE)
    assert leave.source == BOT_UID


@pytest.mark.parametrize('is_buffer_full', [True, False])
async def test_leaving_a_server_that_stopped_reading(
    server: FakeRoRServer,
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch,
    *,
    is_buffer_full: bool
) -> None:
    monkeypatch.setattr(ror_connection, 'LEAVE_TIMEOUT_SEC', 0.2)
    loop = asyncio.get_running_loop()

    async with connected(connection):
        server.stop_reading()
        transport = connection._transport._writer.transport
        if not is_buffer_full:
            # The send returns at once, and only the close has to wait.
            transport.set_write_buffer_limits(high=2 ** 30)
        # The sockets buffer some of it too, so write until they are full.
        while transport.get_write_buffer_size() < 2 ** 20:
            transport.write(bytes(2 ** 20))
            await asyncio.sleep(0.01)
        start = loop.time()

    # The send alone would wait for 5 seconds.
    assert loop.time() - start < 2
    assert not bot_tasks()
    assert not connection.is_connected


async def test_leaving_stops_every_task(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    is_listening = asyncio.Event()

    async def on_chat(_: ChatEvent) -> None:
        is_listening.set()
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.05)

    connection.on(ChatEvent, on_chat)
    async with connected(connection):
        await server.send(Frame(MessageType.CHAT, b'hello', PLAYER_UID))
        await is_listening.wait()

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()


async def test_dropped_connection_is_cleaned_up(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    # Windows reports this as a connection reset.
    with pytest.RaisesGroup(pytest.RaisesExc(ConnectionError)) as exc_info:
        async with connected(connection):
            await server.stop()
            await asyncio.sleep(5)

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()
    (error,) = get_errors(caplog)
    assert error == (
        f'Connection to {connection.address} ended: '
        f'{exc_info.value.exceptions[0]!a}'
    )


async def test_server_that_stops_reading_ends_connection(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    # The emitter only logs a listener's error.
    async def on_chat(_: ChatEvent) -> None:
        while True:
            await connection.send_chat('a' * RORNET_MAX_PAYLOAD_LENGTH)

    connection.on(ChatEvent, on_chat)
    reason = 'Server did not read a message within 0.2 seconds'
    loop = asyncio.get_running_loop()

    with pytest.RaisesGroup(pytest.RaisesExc(ConnectionError, match=reason)):
        async with connected(connection):
            connection._transport._send_timeout = 0.2
            # Each message starts a listener, so that sends have to queue.
            for _ in range(3):
                await server.send(
                    Frame(MessageType.CHAT, b'hello', PLAYER_UID)
                )
            server.stop_reading()
            # Without this, a bot that waits for the server would hang the run.
            resume = loop.call_later(3, server.resume_reading)
            await asyncio.sleep(5)

    assert loop.time() < resume.when()
    resume.cancel()
    assert not bot_tasks()
    assert not connection.is_connected
    assert get_errors(caplog)[-1] == (
        f'Connection to {connection.address} ended: '
        f"ConnectionError('{reason}')"
    )


@pytest.mark.parametrize(('reader_error', 'is_reader_first', 'cause'), [
    (ConnectionError('read'), True, "ConnectionError('read')"),
    (ConnectionError('read'), False, "ConnectionResetError('send')"),
    # The rejection itself is logged elsewhere.
    (ConnectionRejectedError('read'), True, None),
    (ConnectionRejectedError('read'), False, None),
])
async def test_drop_that_two_tasks_notice_is_logged_once(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    reader_error: ConnectionError,
    is_reader_first: bool,
    cause: str | None
) -> None:
    async def fail_to_send(_: object) -> None:
        if connection._transport._reader.exception() is None:
            connection._transport._reader.set_exception(reader_error)
            if is_reader_first:
                # The reader's failure cancels the heartbeat here.
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.sleep(5)
        raise ConnectionResetError('send')

    with pytest.RaisesGroup(
        pytest.RaisesExc(type(reader_error), match='read'),
        pytest.RaisesExc(ConnectionResetError, match='send')
    ):
        async with connected(connection):
            monkeypatch.setattr(connection._transport, 'send', fail_to_send)
            await asyncio.sleep(5)

    assert get_errors(caplog) == (
        [] if cause is None
        else [f'Connection to {connection.address} ended: {cause}']
    )


async def test_error_in_block_is_the_only_error(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match='^mine$')):
        async with connected(connection):
            raise ValueError('mine')

    await server.receive(MessageType.USER_LEAVE)
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()
    assert get_problems(caplog) == []


async def test_cancelled_block_leaves_cleanly(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    async def stay_connected() -> None:
        async with connected(connection):
            await asyncio.sleep(60)

    task = asyncio.create_task(stay_connected())
    for _ in range(2):
        await server.receive(MessageType.STREAM_REGISTER)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await server.receive(MessageType.USER_LEAVE)
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()
    assert get_problems(caplog) == []


async def test_error_while_cancelled_reaches_caller(
    connection: RoRConnection
) -> None:
    is_connected = asyncio.Event()

    async def fail_when_cancelled() -> None:
        async with connection:
            is_connected.set()
            try:
                await asyncio.sleep(60)
            finally:
                raise ValueError('mine')

    task = asyncio.create_task(fail_when_cancelled())
    await is_connected.wait()
    task.cancel()
    with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match='^mine$')):
        await task

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()


async def test_drop_while_cancelled_reaches_caller(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    is_connected = asyncio.Event()

    async def stay_connected() -> None:
        async with connection:
            is_connected.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(stay_connected())
    await is_connected.wait()
    connection._transport._reader.feed_eof()
    connection._reader_task.add_done_callback(lambda _: task.cancel())
    with pytest.RaisesGroup(
        pytest.RaisesExc(ConnectionError, match='Server closed the connection')
    ):
        await task

    assert not bot_tasks()
    assert not connection.is_connected
    (error,) = get_errors(caplog)
    assert error == (
        f'Connection to {connection.address} ended: '
        "ConnectionError('Server closed the connection')"
    )


@pytest.mark.parametrize('error', [
    ConnectionResetError('send failed'),
    asyncio.CancelledError(),
])
async def test_failure_to_send_user_leave(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException
) -> None:
    is_cancelled = isinstance(error, asyncio.CancelledError)

    with (
        pytest.raises(asyncio.CancelledError) if is_cancelled
        else contextlib.nullcontext()
    ):
        async with connected(connection):
            monkeypatch.setattr(
                connection._transport,
                'send',
                AsyncMock(side_effect=error)
            )

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()


async def test_failure_to_close_socket(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    wait_closed = AsyncMock(side_effect=ConnectionResetError)

    async with connected(connection):
        monkeypatch.setattr(
            connection._transport._writer,
            'wait_closed',
            wait_closed
        )

    wait_closed.assert_awaited_once()
    assert not connection.is_connected
    assert connection._transport._writer.is_closing()


async def test_leaving_without_connection_does_nothing(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    await connection.__aexit__(None, None, None)

    server.user_info_reply = Frame(MessageType.BANNED)
    with pytest.raises(ConnectionRejectedError, match='banned'):
        await connection.__aenter__()
    await connection.__aexit__(None, None, None)

    await server.stop()
    with pytest.raises(ConnectionRefusedError):
        await connection.__aenter__()
    await connection.__aexit__(None, None, None)

    assert server._received[MessageType.USER_LEAVE].empty()


async def test_payload_in_two_writes(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    data = Frame(MessageType.CHAT, b'hello', PLAYER_UID).pack()

    async with connected(connection):
        await server.send_bytes(data[:-2])
        # Let the bot read the first part before the rest arrives.
        await asyncio.sleep(0.2)
        await server.send_bytes(data[-2:])

        chat = await asyncio.wait_for(chats.get(), timeout=5)
        assert chat == (PLAYER_UID, 'hello')


async def test_oversized_header_ends_connection(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    header = struct.pack('<IiII', MessageType.CHAT, PLAYER_UID, 0, 8193)

    with pytest.RaisesGroup(
        pytest.RaisesExc(ConnectionError, match='size=8193 max=8192')
    ):
        async with connected(connection):
            await server.send_bytes(header)
            # The connection ends without waiting for the payload.
            await asyncio.sleep(5)


async def test_unknown_message_type_is_skipped(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    async with connected(connection):
        await server.send(Frame(9999, b'unknown', PLAYER_UID))
        await server.send(Frame(MessageType.CHAT, b'hello', PLAYER_UID))

        chat = await asyncio.wait_for(chats.get(), timeout=5)
        assert chat == (PLAYER_UID, 'hello')


# A player with a character stream has room for the streams of `FULL`. The
# bot gets them before `ONE_TOO_MANY`.
FULL = tuple(
    make_spawn(PLAYER_UID, sid)
    for sid in range(100, 100 + MAX_STREAMS_PER_USER - 1)
)
ONE_TOO_MANY = make_spawn(PLAYER_UID, 99)


@pytest.mark.parametrize('frame', [
    pytest.param(frame, id=f'{MessageType(frame.type).name}-{case}')
    for case, frame in (
        # Messages that need a payload.
        ('empty', Frame(MessageType.HELLO)),
        ('empty', Frame(MessageType.WELCOME, source=BOT_UID)),
        ('empty', Frame(MessageType.NET_QUALITY, source=-1)),
        ('empty', Frame(MessageType.USER_JOIN, source=9)),
        ('empty', Frame(MessageType.USER_INFO, source=PLAYER_UID)),
        ('empty', Frame(MessageType.STREAM_REGISTER, source=PLAYER_UID)),
        (
            'empty',
            Frame(MessageType.STREAM_REGISTER_RESULT, source=PLAYER_UID)
        ),
        (
            'empty',
            Frame(MessageType.STREAM_DATA, b'', PLAYER_UID, CHARACTER_SID)
        ),
        # Messages with a payload that the bot can't read.
        (
            'unknown-stream-type',
            Frame(
                MessageType.STREAM_REGISTER,
                pack_stream(4, 'default'),
                PLAYER_UID,
                12
            )
        ),
        # A stream in the bot's name, with the id of its character stream.
        (
            'forged-origin',
            Frame(
                MessageType.STREAM_REGISTER,
                pack_stream(StreamType.CHAT, 'chat', BOT_UID, CHARACTER_SID),
                PLAYER_UID,
                CHARACTER_SID
            )
        ),
        (
            'other-stream-id',
            Frame(
                MessageType.STREAM_REGISTER,
                pack_stream(StreamType.CHAT, 'chat', sid=13),
                PLAYER_UID,
                12
            )
        ),
        ('too-many', ONE_TOO_MANY),
    )
])
async def test_bad_packet_is_logged_and_skipped(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture,
    frame: Frame
) -> None:
    async with connected(connection):
        await send_player(server)
        for earlier in FULL if frame is ONE_TOO_MANY else ():
            await server.send(earlier)
        await server.send(frame)
        await expect_chat(server, chats)

        (problem,) = get_problems(caplog)
        assert problem.startswith(
            f'[PCKT] Skipped unreadable type={frame.type} uid={frame.source} '
            f'sid={frame.stream_id} size={len(frame.payload)}: '
        )


async def test_leaving_logs_the_unreadable_packets_that_are_left(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture
) -> None:
    async with connected(connection):
        await send_player(server)
        for _ in range(3):
            await server.send(Frame(MessageType.USER_INFO, b'', PLAYER_UID))
        await expect_chat(server, chats)
        assert len(get_problems(caplog)) == 1

    _, summary = get_problems(caplog)
    assert summary == (
        f'[PCKT] Skipped 2 more unreadable type={int(MessageType.USER_INFO)} '
        f'uid={PLAYER_UID}'
    )


async def test_failed_attempt_logs_the_unreadable_packets_that_are_left(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    connection._unreadable_packets.add(
        packet := Packet(MessageType.HELLO, -1, 0),
        ValueError('Bad')
    )
    connection._unreadable_packets.add(packet, ValueError('Bad'))
    connection._handshake_timeout = 0.1
    server.hello_reply = None

    with pytest.raises(ConnectionError, match='did not reply'):
        await connection.__aenter__()

    _, summary = get_problems(caplog)
    assert summary == (
        f'[PCKT] Skipped 1 more unreadable type={int(MessageType.HELLO)} '
        'uid=-1'
    )


@pytest.mark.parametrize('frame', [
    pytest.param(frame, id=f'{MessageType(frame.type).name}-{case}')
    for case, frame in (
        ('ignored', Frame(MessageType.SERVER_VERSION, b'1')),
        ('ignored', Frame(MessageType.SERVER_SETTINGS, b'1')),
        ('ignored', Frame(MessageType.MASTER_SERVER_INFO, b'1')),
        (
            'ignored',
            Frame(MessageType.STREAM_DATA_DISCARDABLE, b'1', PLAYER_UID, 10)
        ),
        # Messages that can be empty.
        ('empty', Frame(MessageType.CHAT, b'', PLAYER_UID)),
        ('empty', Frame(MessageType.PRIVATE_CHAT, b'', PLAYER_UID)),
        ('empty', Frame(MessageType.GAME_CMD, b'', source=-1)),
        ('null-first', Frame(MessageType.CHAT, b'\x00hi', PLAYER_UID)),
    )
])
async def test_harmless_packet_is_skipped(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture,
    frame: Frame
) -> None:
    async with connected(connection):
        await send_player(server)
        await server.send(frame)
        await expect_chat(server, chats)

        assert get_problems(caplog) == []


@pytest.mark.parametrize('frame', [
    pytest.param(frame, id=f'{MessageType(frame.type).name}-{case}')
    for case, frame in (
        (
            'user',
            Frame(
                MessageType.STREAM_REGISTER,
                pack_stream(StreamType.CHARACTER, 'default', uid=99),
                99,
                12
            )
        ),
        ('user', Frame(MessageType.STREAM_DATA, b'data', 99, 12)),
        ('stream', Frame(MessageType.STREAM_DATA, b'data', PLAYER_UID, 12)),
        ('user', Frame(MessageType.STREAM_UNREGISTER, b'', 99, 12)),
        ('stream', Frame(MessageType.STREAM_UNREGISTER, b'', PLAYER_UID, 12)),
        ('user', Frame(MessageType.USER_LEAVE, b'bye', 99)),
    )
])
async def test_unknown_user_or_stream_is_skipped(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture,
    frame: Frame
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')

    async with connected(connection):
        await send_player(server)
        await server.send(frame)
        await expect_chat(server, chats)

        assert get_problems(caplog) == []
        skipped = [
            record for record in caplog.records
            if record.message.startswith(f'[PCKT] Skipped type={frame.type}')
        ]
        assert [record.levelno for record in skipped] == [logging.DEBUG]
        assert 'unregistered a stream' not in caplog.text


@pytest.mark.parametrize('payload', [
    # The id of another stream, which must stay.
    pytest.param(struct.pack('<I', CHARACTER_SID), id='stream id'),
    pytest.param(b'other', id='other size'),
])
async def test_unregister_with_payload_removes_stream(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture,
    payload: bytes
) -> None:
    events: list[StreamUnregisterEvent] = []
    connection.on(StreamUnregisterEvent, events.append)

    async with connected(connection):
        await send_player(server)
        await server.send(make_spawn(PLAYER_UID, 12))
        await server.send(Frame(
            MessageType.STREAM_UNREGISTER,
            payload,
            PLAYER_UID,
            12
        ))
        await expect_chat(server, chats)

        user = connection.users[PLAYER_UID]
        user.get_stream(CHARACTER_SID)
        with pytest.raises(StreamNotFoundError):
            user.get_stream(12)

    assert events == [StreamUnregisterEvent(PLAYER_UID, 12)]
    assert get_problems(caplog) == []


@pytest.mark.parametrize('reason', [b'', b'cut \xf0\x9f'])
async def test_user_leave_removes_user(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    reason: bytes
) -> None:
    async with connected(connection):
        await send_player(server)
        await server.send(Frame(MessageType.USER_LEAVE, reason, PLAYER_UID))
        await expect_chat(server, chats)

        assert list(connection.users) == [BOT_UID]


async def test_own_user_leave_ends_connection(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.RaisesGroup(
        pytest.RaisesExc(ConnectionError, match='Disconnected from the server')
    ):
        async with connected(connection):
            # A long kick message can end in the middle of a character.
            frame = Frame(MessageType.USER_LEAVE, b'cut \xf0\x9f', BOT_UID)
            await server.send(frame)
            await asyncio.sleep(5)

    (error,) = get_errors(caplog)
    assert error.startswith(f'Connection to {connection.address} ended: ')
    assert "Disconnected from the server: 'cut \\ufffd'" in error


@pytest.mark.parametrize(('stream_type', 'name'), [
    (StreamType.CHAT, 'other'),
    (StreamType.CHARACTER, 'other'),
    (StreamType.AI, 'traffic'),
    (StreamType.CHARACTER, 'cut\udcef'),
    # Names that `TruckFile` can't get an actor type from.
    (StreamType.ACTOR, 'thing.machine'),
    (StreamType.ACTOR, 'no-extension'),
    (StreamType.ACTOR, ''),
])
async def test_unusual_stream_is_registered(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    stream_type: StreamType,
    name: str
) -> None:
    streams: list[Stream] = []
    connection.on(
        StreamRegisterEvent,
        lambda event: streams.append(event.stream)
    )

    async with connected(connection):
        await send_player(server)
        await server.send(Frame(
            MessageType.STREAM_REGISTER,
            pack_stream(stream_type, name, sid=12),
            PLAYER_UID,
            12
        ))
        await expect_chat(server, chats)

        _, stream = streams  # The first is the player's character.
        assert stream.register.type is stream_type
        assert stream.register.name == name.replace('\udcef', '\ufffd')
        assert connection.users[PLAYER_UID].get_stream(12) is stream
        assert stream.actor_type is None


async def test_ai_stream_data_is_accepted(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture
) -> None:
    async with connected(connection):
        await send_player(server)
        await server.send(Frame(
            MessageType.STREAM_REGISTER,
            pack_stream(StreamType.AI, 'traffic', sid=12),
            PLAYER_UID,
            12
        ))
        await server.send(
            Frame(MessageType.STREAM_DATA, b'data', PLAYER_UID, 12)
        )
        await expect_chat(server, chats)

        assert connection.users[PLAYER_UID].get_position(12) is None
        assert get_problems(caplog) == []


async def test_attempt_after_failed_handshake_starts_fresh(
    server: FakeRoRServer,
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    register_stream = connection.register_stream

    async def register_and_fail(stream: StreamRegister) -> int:
        await register_stream(stream)
        raise TimeoutError

    tasks = asyncio.all_tasks()
    with monkeypatch.context() as patch:
        patch.setattr(connection, 'register_stream', register_and_fail)
        async with asyncio.timeout(5):
            with pytest.raises(TimeoutError):
                await connection.__aenter__()

    connection._net_quality = 1

    assert connection._reader_task.done()
    assert connection._transport._writer.is_closing()
    # The fake server has a task of its own for each connection.
    assert not {
        task for task in asyncio.all_tasks() - tasks
        if 'RoRConnection' in repr(task.get_coro())
    }

    assert len(connection.users) == 0

    async with connected(connection):
        assert list(connection.users) == [BOT_UID]
        assert connection.user_count == 0
        assert connection.users.stats.user_count == 0
        assert connection.users[BOT_UID].stream_ids == [10, 11]
        assert connection._net_quality == 0

    first = await server.receive(MessageType.USER_INFO)
    assert await server.receive(MessageType.USER_INFO) == first


@pytest.mark.parametrize('text', [
    'x' * RORNET_MAX_PAYLOAD_LENGTH,
    'x' * (RORNET_MAX_PAYLOAD_LENGTH + 1),
    # The limit is inside a character.
    'é' * RORNET_MAX_PAYLOAD_LENGTH,
])
async def test_chat_fits_the_protocol(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture,
    text: str
) -> None:
    async with connected(connection):
        await connection.send_chat(text)
        frame = await server.receive(MessageType.CHAT)

    size = len(frame.payload)
    assert RORNET_MAX_PAYLOAD_LENGTH - 1 <= size <= RORNET_MAX_PAYLOAD_LENGTH
    assert text.startswith(frame.payload.decode())
    is_cut = len(text.encode()) > RORNET_MAX_PAYLOAD_LENGTH
    assert ('Cut a message' in caplog.text) == is_cut


async def test_node_data_is_not_logged(
    server: FakeRoRServer,
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')
    received: asyncio.Future[StreamDataEvent] = asyncio.Future()
    connection.on(StreamDataEvent, received.set_result)
    payload = pack_truck(20) + b'NODES' * 100

    async with connected(connection):
        await send_player(server)
        await server.send(make_spawn(PLAYER_UID, 12))
        await server.send(
            Frame(MessageType.STREAM_DATA, payload, PLAYER_UID, 12)
        )
        event = await asyncio.wait_for(received, timeout=5)
        assert isinstance(event.data, ActorStreamData)
        await connection.send(
            MessageType.STREAM_DATA,
            event.data.pack(),
            stream_id=12
        )

    assert event.data.pack() == payload
    assert 'stream_data=ActorStreamData(time=1, ' in caplog.text
    assert caplog.text.count('<500 more>') == 2
    assert 'NODES' not in caplog.text


OWN_TRUCK = [make_spawn(PLAYER_UID, 12), make_drive(PLAYER_UID, 12, 20)]
OTHER_TRUCK = [make_spawn(DRIVER_UID, 12), make_drive(DRIVER_UID, 12, 30)]


@pytest.mark.parametrize(('frames', 'x'), [
    pytest.param([], None, id='has not moved'),
    pytest.param([make_walk(10)], 10, id='walker'),
    pytest.param(
        [*OWN_TRUCK, make_walk(10), make_drive(PLAYER_UID, 12, 20)],
        10,
        id='walker with a parked vehicle'
    ),
    pytest.param(
        [make_walk(10), *OWN_TRUCK, make_attach(PLAYER_UID, 12)],
        20,
        id='driver'
    ),
    pytest.param(
        [
            *OWN_TRUCK,
            make_attach(PLAYER_UID, 12),
            make_spawn(PLAYER_UID, 13),
            make_drive(PLAYER_UID, 13, 40),
        ],
        20,
        id='driver with a second vehicle'
    ),
    pytest.param(OWN_TRUCK, 20, id='driver from before the bot joined'),
    pytest.param(
        [
            *OWN_TRUCK,
            make_spawn(PLAYER_UID, 13),
            Frame(MessageType.STREAM_UNREGISTER, b'', PLAYER_UID, 12),
            make_drive(PLAYER_UID, 13, 40),
        ],
        40,
        id='wrong guess that is removed'
    ),
    pytest.param(
        [make_walk(10), *OTHER_TRUCK, make_attach(DRIVER_UID, 12)],
        30,
        id='passenger'
    ),
    pytest.param(
        [
            *OTHER_TRUCK,
            make_attach(DRIVER_UID, 12),
            *OWN_TRUCK,
        ],
        30,
        id='passenger with a parked vehicle'
    ),
    pytest.param(
        [make_attach(DRIVER_UID, 12), *OWN_TRUCK],
        None,
        id='attach before the registration'
    ),
    pytest.param(
        [make_attach(DRIVER_UID, 12), *OWN_TRUCK, *OTHER_TRUCK],
        30,
        id='registration after the attach'
    ),
    pytest.param(
        [
            make_walk(10),
            *OTHER_TRUCK,
            make_attach(DRIVER_UID, 12),
            DETACH,
            make_drive(DRIVER_UID, 12, 35),
        ],
        10,
        id='detach'
    ),
    pytest.param(
        [
            make_walk(10),
            *OTHER_TRUCK,
            make_attach(DRIVER_UID, 12),
            Frame(MessageType.STREAM_UNREGISTER, b'', DRIVER_UID, 12),
        ],
        None,
        id='vehicle is removed'
    ),
    pytest.param(
        [
            make_walk(10),
            *OTHER_TRUCK,
            make_attach(DRIVER_UID, 12),
            Frame(MessageType.USER_LEAVE, b'bye', DRIVER_UID),
        ],
        None,
        id='driver leaves'
    ),
    pytest.param(
        [
            make_walk(10),
            *OTHER_TRUCK,
            make_attach(DRIVER_UID, 12),
            Frame(MessageType.USER_LEAVE, b'bye', DRIVER_UID),
            DETACH,
        ],
        10,
        id='detach after the driver leaves'
    ),
])
async def test_current_stream(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    frames: list[Frame],
    x: float | None
) -> None:
    async with connected(connection):
        await send_player(server)
        await send_player(server, DRIVER_UID)
        for frame in frames:
            await server.send(frame)
        await expect_chat(server, chats)

        user = connection.users[PLAYER_UID]
        if x is None:
            with pytest.raises(StreamNotFoundError):
                connection.users.get_current_stream(user)
        else:
            stream = connection.users.get_current_stream(user)
            assert stream.position == Vector3(x=x)


async def test_riding_does_not_count_as_a_distance(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    async with connected(connection):
        await send_player(server)
        await send_player(server, DRIVER_UID)
        for frame in (
            make_walk(10),
            *OTHER_TRUCK,
            make_attach(DRIVER_UID, 12),
            make_drive(DRIVER_UID, 12, 35),
            DETACH,
            make_walk(15),
        ):
            await server.send(frame)
        await expect_chat(server, chats)

        passenger = connection.users[PLAYER_UID].stats
        driver = connection.users[DRIVER_UID].stats
        assert (passenger.meters_walked, passenger.meters_driven) == (5, 0)
        assert (driver.meters_walked, driver.meters_driven) == (0, 5)


async def test_current_stream_of_the_bot(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    register = stream_register_factory(
        pack_stream(StreamType.ACTOR, 'agorao.truck')
    )

    async with connected(connection):
        bot = connection.users[BOT_UID]
        await connection.move_bot(Vector3(x=5))
        sid = await connection.register_stream(register)
        # The first position never counts as a distance.
        for x in 40, 50:
            await connection.send_actor_stream_data(
                sid,
                ActorStreamData.from_bytes(pack_truck(x))
            )
        character = connection.users.get_current_stream(bot)
        assert character is bot.get_stream(connection.character_sid)
        assert character.position == Vector3(x=5)

        # A player gets into the vehicle that the bot plays back.
        await send_player(server)
        await server.send(make_attach(BOT_UID, sid))
        await expect_chat(server, chats)

        player = connection.users[PLAYER_UID]
        vehicle = connection.users.get_current_stream(player)
        assert vehicle.position == Vector3(x=50)
        assert bot.stats.meters_driven == 0


async def register_truck(connection: RoRConnection) -> int:
    """Register a vehicle of the bot, and get its stream id"""
    return await connection.register_stream(
        stream_register_factory(pack_stream(StreamType.ACTOR, 'agorao.truck'))
    )


async def send_truck(
    server: FakeRoRServer,
    connection: RoRConnection,
    sid: int
) -> int:
    """Send a frame of the bot's vehicle, and get the time that arrives"""
    await connection.send_actor_stream_data(
        sid,
        ActorStreamData.from_bytes(pack_truck(0))
    )
    while True:
        # The bot's character sends the same type.
        frame = await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        if frame.stream_id == sid:
            return ActorStreamData.from_bytes(frame.payload).time


@pytest.mark.parametrize(
    ('days', 'expected_time'),
    [
        pytest.param(20, 1_728_000_000, id='fits'),
        pytest.param(25, 2_160_000_000 - 2**31, id='restarts'),
    ]
)
async def test_actor_time_restarts_when_the_field_is_full(
    server: FakeRoRServer,
    connection: RoRConnection,
    days: int,
    expected_time: int
) -> None:
    async with connected(connection):
        sid = await register_truck(connection)
        connection._joined_at -= days * 24 * 60 * 60
        sent_time = await send_truck(server, connection, sid)

    assert 0 <= sent_time - expected_time < 5000


async def test_system_clock_does_not_change_the_actor_time(
    server: FakeRoRServer,
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    sent_times = []

    async with connected(connection):
        sid = await register_truck(connection)
        for clock_change in 0, -3600, 3600:
            clock = Mock(return_value=now + clock_change)
            monkeypatch.setattr(time, 'time', clock)
            sent_times.append(await send_truck(server, connection, sid))
            await asyncio.sleep(0.05)
        assert isinstance(connection.connect_time, datetime)

    first, second, third = sent_times
    assert 0 <= first < second < third < 5000


async def test_handlers_emit_events(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture
) -> None:
    events: list[Event] = []
    actor = pack_stream(StreamType.ACTOR, 'agorao.truck', sid=12)
    position = struct.pack('<i3fff10s', 1, 1.5, 2.5, 3.5, 0.75, 0.0, b'Walk')
    attach = struct.pack('<iiii', 2, PLAYER_UID, 12, 0)
    truck = struct.pack(
        '<ifffifffII3f',
        *(1, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0, 0, 4.5, 5.5, 6.5)
    )

    async with connected(connection):
        for event_type in Event.__subclasses__():
            if event_type is not FrameStepEvent:
                connection.on(event_type, events.append)
        await send_player(server)
        for frame in (
            Frame(MessageType.STREAM_REGISTER, actor, PLAYER_UID, 12),
            Frame(MessageType.STREAM_REGISTER_RESULT, actor, PLAYER_UID, 12),
            Frame(MessageType.STREAM_DATA, position, PLAYER_UID, 11),
            Frame(MessageType.STREAM_DATA, attach, PLAYER_UID, 11),
            Frame(MessageType.STREAM_DATA, truck, PLAYER_UID, 12),
        ):
            await server.send(frame)
        await expect_chat(server, chats)

        assert connection.user_count == 1
        user = connection.users[PLAYER_UID]
        character = user.get_stream(CHARACTER_SID)
        vehicle = user.get_stream(12)
        assert connection.users.get_current_stream(user) is vehicle
        assert user.get_position(CHARACTER_SID) == Vector3(
            x=1.5,
            y=2.5,
            z=3.5
        )
        assert user.get_rotation(CHARACTER_SID) == 0.75
        assert user.get_position(12) == Vector3(
            x=4.5,
            y=5.5,
            z=6.5
        )

        for frame in (
            Frame(MessageType.STREAM_UNREGISTER, b'', PLAYER_UID, 12),
            Frame(MessageType.USER_LEAVE, b'bye', PLAYER_UID),
            Frame(MessageType.USER_JOIN, user.info.pack(), PLAYER_UID),
        ):
            await server.send(frame)
        await expect_chat(server, chats)

        # The bot tells the player that it accepts the vehicle.
        reply = await server.receive(MessageType.STREAM_REGISTER_RESULT)
        assert (reply.source, reply.stream_id) == (BOT_UID, 12)
        assert ActorStreamRegister.from_bytes(reply.payload).status is (
            ActorStreamStatus.SUCCESS
        )

    assert get_problems(caplog) == []
    assert isinstance(events[3], StreamRegisterResultEvent)
    result = events[3].register
    assert isinstance(result, ActorStreamRegister)
    assert result.origin_stream_id == 12
    assert events == [
        UserInfoEvent(PLAYER_UID, user.info),
        StreamRegisterEvent(PLAYER_UID, character),
        StreamRegisterEvent(PLAYER_UID, vehicle),
        StreamRegisterResultEvent(PLAYER_UID, result),
        StreamDataEvent(
            PLAYER_UID,
            character,
            CharacterPositionStreamData.from_bytes(position)
        ),
        StreamDataEvent(
            PLAYER_UID,
            character,
            CharacterAttachStreamData.from_bytes(attach)
        ),
        StreamDataEvent(
            PLAYER_UID,
            vehicle,
            ActorStreamData.from_bytes(truck)
        ),
        ChatEvent(PLAYER_UID, 'hello'),
        StreamUnregisterEvent(PLAYER_UID, 12),
        UserLeaveEvent(PLAYER_UID, user),
        UserJoinEvent(PLAYER_UID, user.info),
        ChatEvent(PLAYER_UID, 'hello'),
    ]


@pytest.mark.parametrize('frame', [
    pytest.param(frame, id=MessageType(frame.type).name)
    for frame in (
        Frame(MessageType.USER_JOIN, b'', BOT_UID),
        # The bot takes its rights from this one, but tells no listener.
        Frame(MessageType.USER_INFO, make_user_info(BOT_UID), BOT_UID),
        Frame(MessageType.CHAT, b'mine', BOT_UID),
        Frame(MessageType.PRIVATE_CHAT, b'mine', BOT_UID),
        Frame(MessageType.GAME_CMD, b'mine', BOT_UID),
        Frame(MessageType.STREAM_REGISTER, b'', BOT_UID, 10),
        Frame(MessageType.STREAM_DATA, b'', BOT_UID, CHARACTER_SID),
        Frame(MessageType.STREAM_UNREGISTER, b'', BOT_UID, CHARACTER_SID),
    )
])
async def test_own_messages_are_ignored(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]],
    caplog: pytest.LogCaptureFixture,
    frame: Frame
) -> None:
    events: list[Event] = []

    async with connected(connection):
        for event_type in Event.__subclasses__():
            if event_type not in (ChatEvent, FrameStepEvent):
                connection.on(event_type, events.append)
        await server.send(frame)
        # This also checks that no other chat message came first.
        await expect_chat(server, chats)

    assert events == []
    assert get_problems(caplog) == []


async def test_own_user_info_updates_the_bot(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    assert connection.auth_status is AuthStatus.NONE

    async with connected(connection):
        bot = connection.users[BOT_UID]
        streams = list(bot.stream_ids)

        for auth in (AuthStatus.MOD | AuthStatus.RANKED, AuthStatus.NONE):
            server.bot_auth = auth
            await server.send(server.make_bot_info())
            await expect_chat(server, chats)

            assert connection.auth_status == auth
            assert connection.users[BOT_UID] is bot
            assert bot.auth_status == auth
            # The server's message has neither of them.
            assert bot.info.user_token == hash_secret('')
            assert bot.info.server_password == hash_secret('')
            assert bot.stream_ids == streams


async def test_server_sends_the_bot_its_own_user_info(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    async with connected(connection):
        server.bot_auth = AuthStatus.MOD
        # The first stream data makes the server send it.
        await connection.move_bot(Vector3(x=1))
        await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        await expect_chat(server, chats)

        assert connection.auth_status is AuthStatus.MOD


async def test_sent_frames(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    walk = struct.pack('<i3fff10s', 1, 1.5, 2.5, 3.5, 0.75, 0.0, b'Walk')
    truck = pack_truck(40)
    attach = make_attach(PLAYER_UID, 12).payload

    async with connected(connection):
        await connection.send_chat('hi')
        await connection.send_private_chat(PLAYER_UID, 'hi')
        await connection.send_game_cmd('cmd')
        for data in (
            CharacterPositionStreamData.from_bytes(walk),
            ActorStreamData.from_bytes(truck),
            CharacterAttachStreamData.from_bytes(attach),
            CharacterDetachStreamData.from_bytes(DETACH.payload),
        ):
            await connection.send_stream_data(CHARACTER_SID, data)
        await connection.unregister_stream(CHARACTER_SID)

        for frame in (
            Frame(MessageType.HELLO, b'RoRnet_2.45', 0, 10),
            Frame(MessageType.CHAT, b'hi', BOT_UID, 10),
            Frame(
                MessageType.PRIVATE_CHAT,
                struct.pack('<I8000s', PLAYER_UID, b'hi'),
                BOT_UID,
                10
            ),
            Frame(MessageType.GAME_CMD, b'cmd', BOT_UID, 0),
            Frame(MessageType.STREAM_DATA_DISCARDABLE, walk, BOT_UID, 11),
            Frame(MessageType.STREAM_DATA_DISCARDABLE, truck, BOT_UID, 11),
            Frame(MessageType.STREAM_DATA, attach, BOT_UID, 11),
            Frame(MessageType.STREAM_DATA, DETACH.payload, BOT_UID, 11),
            Frame(MessageType.STREAM_UNREGISTER, b'', BOT_UID, 11),
        ):
            assert await server.receive(MessageType(frame.type)) == frame

        user_info = await server.receive(MessageType.USER_INFO)
        assert (user_info.source, user_info.stream_id) == (0, 10)

    leave = await server.receive(MessageType.USER_LEAVE)
    assert leave == Frame(MessageType.USER_LEAVE, b'', BOT_UID, 12)
