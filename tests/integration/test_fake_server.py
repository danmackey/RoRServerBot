import asyncio

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from tests.integration.fake_server import FakeRoRServer, Frame


@pytest.mark.parametrize(('attribute', 'request_type'), [
    ('hello_reply', MessageType.HELLO),
    ('user_info_reply', MessageType.USER_INFO),
])
async def test_scripted_replies(
    server: FakeRoRServer,
    attribute: str,
    request_type: MessageType
) -> None:
    rejection = Frame(MessageType.BANNED).pack()
    request = Frame(request_type).pack()
    async with asyncio.timeout(5):
        setattr(server, attribute, None)
        first_reader, first = await asyncio.open_connection(
            server.host,
            server.port
        )
        first.write(request)
        await server.receive(request_type)

        # The first connection stays open, as when a bot gives up on it.
        setattr(server, attribute, Frame(MessageType.BANNED))
        second_reader, second = await asyncio.open_connection(
            server.host,
            server.port
        )
        second.write(request)
        assert await second_reader.readexactly(len(rejection)) == rejection

        # The answer to a leave goes to the connection that left. It is also
        # the first thing that the first connection receives.
        first.write(Frame(MessageType.USER_LEAVE).pack())
        leave = await first_reader.read()
        assert leave.endswith(b'disconnected on request')
        assert len(leave) == len(rejection) + len(b'disconnected on request')

        first.close()
        second.close()


async def test_registrations_are_sent_back_once(server: FakeRoRServer) -> None:
    early = [
        Frame(MessageType.STREAM_REGISTER, b'chat', 7, 10),
        Frame(MessageType.STREAM_REGISTER, b'character', 7, 11),
    ]
    late = Frame(MessageType.STREAM_REGISTER, b'actor', 7, 12)
    data = Frame(MessageType.STREAM_DATA, b'data', 7, 11)
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_connection(
            server.host,
            server.port
        )
        for frame in (*early, data, late, data):
            writer.write(frame.pack())
        writer.write(Frame(MessageType.USER_LEAVE).pack())

        received = await reader.read()
        assert received.startswith(b''.join(frame.pack() for frame in early))
        assert received.count(b'chat') == 1
        assert b'actor' not in received

        writer.close()


async def test_stop_closes_every_connection(server: FakeRoRServer) -> None:
    async with asyncio.timeout(5):
        writers = []
        for _ in range(2):
            _, writer = await asyncio.open_connection(server.host, server.port)
            writer.write(Frame(MessageType.CHAT).pack())
            await server.receive(MessageType.CHAT)
            writers.append(writer)

        await server.stop()

        for writer in writers:
            writer.close()
