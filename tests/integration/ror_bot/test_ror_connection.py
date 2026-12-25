import asyncio
import struct

import pytest
from pydantic import ValidationError

from ror_server_bot import RORNET_VERSION
from ror_server_bot.ror_bot import RoRClientEvents
from ror_server_bot.ror_bot.enums import MessageType, StreamType
from ror_server_bot.ror_bot.models import stream_register_factory
from ror_server_bot.ror_bot.ror_connection import RoRConnection
from tests.integration.fake_server import (
    BOT_UID,
    connected,
    FakeRoRServer,
    Frame,
)

PLAYER_UID = 8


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


async def test_chat_packet_emits_event(
    server: FakeRoRServer,
    connection: RoRConnection,
    chats: asyncio.Queue[tuple[int, str]]
) -> None:
    async with connected(connection):
        await server.send(Frame(MessageType.CHAT, b'hello', PLAYER_UID))

        chat = await asyncio.wait_for(chats.get(), timeout=5)
        assert chat == (PLAYER_UID, 'hello')


async def test_leaving_sends_user_leave(
    server: FakeRoRServer,
    connection: RoRConnection
) -> None:
    async with connected(connection):
        pass

    leave = await server.receive(MessageType.USER_LEAVE)
    assert leave.source == BOT_UID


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
