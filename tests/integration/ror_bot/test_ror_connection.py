import asyncio
import contextlib
import struct
import time
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from ror_server_bot import RORNET_VERSION
from ror_server_bot.ror_bot import RoRClientEvents
from ror_server_bot.ror_bot.enums import MessageType, StreamType
from ror_server_bot.ror_bot.models import (
    CharacterPositionStreamData,
    stream_register_factory,
    StreamRegister,
    Vector3,
)
from ror_server_bot.ror_bot.ror_connection import (
    ConnectionRejectedError,
    RoRConnection,
    SERVER_UID,
)
from tests.integration.fake_server import (
    BOT_UID,
    connected,
    FakeRoRServer,
    Frame,
)

PLAYER_UID = 8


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

    def on_chat(uid: int, message: str) -> None:
        queue.put_nowait((uid, message))

    connection.on(RoRClientEvents.CHAT, on_chat)
    return queue


async def test_event_reaches_async_listener(
    connection: RoRConnection
) -> None:
    received: asyncio.Future[str] = asyncio.Future()

    async def on_chat(message: str) -> None:
        received.set_result(message)

    connection.on(RoRClientEvents.CHAT, on_chat)
    connection._emit(RoRClientEvents.CHAT, 'hello')

    assert await asyncio.wait_for(received, timeout=1) == 'hello'


async def test_event_reaches_decorated_listener(
    connection: RoRConnection
) -> None:
    received: asyncio.Future[str] = asyncio.Future()

    @connection.on(RoRClientEvents.CHAT)
    async def on_chat(message: str) -> None:
        received.set_result(message)

    connection._emit(RoRClientEvents.CHAT, 'hello')

    assert await asyncio.wait_for(received, timeout=1) == 'hello'

    # A listener can remove itself by its decorated name.
    connection.remove_listener(RoRClientEvents.CHAT, on_chat)


async def test_connect_registers_streams(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    async with connected(connection):
        assert connection.is_connected
        assert connection.unique_id == BOT_UID

        hello = await server.receive(MessageType.HELLO)
        assert hello.payload == RORNET_VERSION.encode()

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
    attribute: str,
    message_type: MessageType,
    reason: str
) -> None:
    setattr(server, attribute, Frame(message_type))

    # Shorter than the handshake's own timeout.
    async with asyncio.timeout(2):
        with pytest.raises(ConnectionRejectedError, match=f'^{reason}$'):
            await connection.__aenter__()

    assert not connection.is_connected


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


async def test_rejection_after_handshake_ends_connection(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    with pytest.RaisesGroup(
        pytest.RaisesExc(ConnectionRejectedError, match='RoR Client is banned')
    ):
        async with connected(connection):
            await server.send(Frame(MessageType.BANNED))
            await asyncio.sleep(5)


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


async def test_private_chat_payload(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    async with connected(connection):
        await connection.send_private_chat(PLAYER_UID, 'hello')

        frame = await server.receive(MessageType.PRIVATE_CHAT)
        assert len(frame.payload) == 8004
        assert frame.payload == struct.pack('<I8000s', PLAYER_UID, b'hello')


async def test_net_quality_is_signed(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    received: asyncio.Future[int] = asyncio.Future()
    connection.on(RoRClientEvents.NET_QUALITY, received.set_result)

    async with connected(connection):
        payload = struct.pack('<i', -1)
        await server.send(Frame(MessageType.NET_QUALITY, payload, source=-1))

        assert await asyncio.wait_for(received, timeout=5) == -1


async def test_heartbeat(server: FakeRoRServer) -> None:
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host=server.host,
        port=server.port,
        # Shorter than the loop's sleep of 0.1 seconds, so that the elapsed
        # time differs from the interval.
        heartbeat_interval=0.05,
    )
    position = Vector3(x=1.5, y=-2.25, z=512.125)
    start_time = time.time()
    animation_time = 0.0

    async with connected(connection):
        # The heartbeat loop has not run yet, so this fails if it resets
        # the bot when it starts.
        connection.position = position
        connection.rotation = 0.75

        for _ in range(5):
            frame = await server.receive(MessageType.STREAM_DATA)
            data = CharacterPositionStreamData.from_bytes(frame.payload)
            assert data.position == position
            assert data.rotation == 0.75
            animation_time += data.animation_time

        # Together, the heartbeats cover the time since the loop started.
        assert 0.4 <= animation_time <= time.time() - start_time + 0.05


async def test_leaving_sends_user_leave(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    async with connected(connection):
        pass

    leave = await server.receive(MessageType.USER_LEAVE)
    assert leave.source == BOT_UID


async def test_leaving_stops_every_task(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    is_listening = asyncio.Event()

    async def on_chat(_uid: int, _message: str) -> None:
        is_listening.set()
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.05)

    connection.on(RoRClientEvents.CHAT, on_chat)
    async with connected(connection):
        await server.send(Frame(MessageType.CHAT, b'hello', PLAYER_UID))
        await is_listening.wait()

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._writer.is_closing()


async def test_dropped_connection_is_cleaned_up(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    # Windows reports this as a connection reset.
    with pytest.RaisesGroup(pytest.RaisesExc(ConnectionError)):
        async with connected(connection):
            await server.stop()
            await asyncio.sleep(5)

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._writer.is_closing()


async def test_error_in_block_is_the_only_error(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    with pytest.RaisesGroup(pytest.RaisesExc(ValueError, match='^mine$')):
        async with connected(connection):
            raise ValueError('mine')

    await server.receive(MessageType.USER_LEAVE)
    assert not connection.is_connected
    assert connection._writer.is_closing()


async def test_cancelled_block_leaves_cleanly(
    server: FakeRoRServer,
    connection: RoRConnection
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
    assert connection._writer.is_closing()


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
    assert connection._writer.is_closing()


async def test_drop_while_cancelled_reaches_caller(
    connection: RoRConnection
) -> None:
    is_connected = asyncio.Event()

    async def stay_connected() -> None:
        async with connection:
            is_connected.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(stay_connected())
    await is_connected.wait()
    connection._reader.feed_eof()
    connection._reader_task.add_done_callback(lambda _: task.cancel())
    with pytest.RaisesGroup(
        pytest.RaisesExc(ConnectionError, match='Server closed the connection')
    ):
        await task

    assert not bot_tasks()
    assert not connection.is_connected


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
                connection,
                '_send',
                AsyncMock(side_effect=error)
            )

    assert not bot_tasks()
    assert not connection.is_connected
    assert connection._writer.is_closing()


async def test_failure_to_close_socket(
    connection: RoRConnection,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    wait_closed = AsyncMock(side_effect=ConnectionResetError)

    async with connected(connection):
        monkeypatch.setattr(connection._writer, 'wait_closed', wait_closed)

    wait_closed.assert_awaited_once()
    assert not connection.is_connected
    assert connection._writer.is_closing()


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


@pytest.mark.xfail(
    strict=True,
    reason='P1-4 (#21): an unknown message type stops the reader loop',
    raises=pytest.RaisesGroup(
        pytest.RaisesExc(ValidationError, match='union_tag_invalid')
    ),
)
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
    assert connection._writer.is_closing()
    # The fake server has a task of its own for each connection.
    assert not {
        task for task in asyncio.all_tasks() - tasks
        if 'RoRConnection' in repr(task.get_coro())
    }

    async with connected(connection):
        assert connection.user_ids == [BOT_UID]
        assert connection.stream_ids == [10, 11]
        assert connection._net_quality == 0

    first = await server.receive(MessageType.USER_INFO)
    assert await server.receive(MessageType.USER_INFO) == first
