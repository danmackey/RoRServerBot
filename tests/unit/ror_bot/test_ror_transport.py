"""How the transport splits a stream into packets, without a socket"""

import asyncio
import logging
import struct
from dataclasses import replace
from unittest.mock import Mock

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.models import Packet
from ror_server_bot.ror_bot.ror_transport import RoRTransport

PLAYER_UID = 8


@pytest.fixture
async def reader() -> asyncio.StreamReader:
    """The stream that a test feeds with what the server sends"""
    return asyncio.StreamReader()


@pytest.fixture
def writer() -> Mock:
    """The stream that receives what the transport sends"""
    return Mock(spec=asyncio.StreamWriter)


@pytest.fixture
def transport(reader: asyncio.StreamReader, writer: Mock) -> RoRTransport:
    return RoRTransport(reader, writer)


def pack_header(message_type: MessageType, size: int) -> bytes:
    """Pack a header from a player"""
    return struct.pack('<IiII', message_type, PLAYER_UID, 3, size)


def make_chat(text: bytes) -> Packet:
    """Make a chat message from a player"""
    return Packet(MessageType.CHAT, PLAYER_UID, 3, text)


async def read_until_closed(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> list[Packet]:
    """Read the packets that were fed, then end the stream"""
    packets: list[Packet] = []

    async def handle(packet: Packet) -> None:
        packets.append(packet)

    reader.feed_eof()
    async with asyncio.timeout(5):
        with pytest.raises(
            ConnectionError,
            match='Server closed the connection'
        ):
            await transport.read_packets(handle)
    return packets


async def test_packets_are_read_in_order(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    reader.feed_data(struct.pack('<IiII', 9999, -1, 0, 0))
    reader.feed_data(pack_header(MessageType.CHAT, 5) + b'hello')

    assert await read_until_closed(transport, reader) == [
        Packet(9999, -1, 0),
        make_chat(b'hello'),
    ]


async def test_split_packet_is_joined(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    packets: asyncio.Queue[Packet] = asyncio.Queue()
    task = asyncio.create_task(transport.read_packets(packets.put))

    data = pack_header(MessageType.CHAT, 5) + b'hello'
    for byte in data:
        assert packets.empty()
        reader.feed_data(bytes([byte]))
        await asyncio.sleep(0)

    packet = await asyncio.wait_for(packets.get(), timeout=5)
    assert packet == make_chat(b'hello')
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(b'', id='between-packets'),
        pytest.param(pack_header(MessageType.CHAT, 5)[:-2], id='in-header'),
        pytest.param(
            pack_header(MessageType.CHAT, 5) + b'hel',
            id='in-payload'
        ),
    ],
)
async def test_closed_connection_raises_connection_error(
    transport: RoRTransport,
    reader: asyncio.StreamReader,
    data: bytes,
) -> None:
    reader.feed_data(data)

    assert await read_until_closed(transport, reader) == []


async def test_largest_payload_is_accepted(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    reader.feed_data(pack_header(MessageType.CHAT, 8192) + b'a' * 8192)

    assert await read_until_closed(transport, reader) == [
        make_chat(b'a' * 8192)
    ]


async def test_oversized_payload_is_not_read(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    reader.feed_data(pack_header(MessageType.CHAT, 8193) + b'a' * 8193)
    reader.feed_eof()

    async def handle(_: Packet) -> None:
        pytest.fail('The packet is too large to handle')

    with pytest.raises(ConnectionError, match='size=8193 max=8192'):
        await transport.read_packets(handle)

    assert await reader.read() == b'a' * 8193


async def test_burst_lets_other_tasks_run(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    order: list[str] = []
    for text in (b'1', b'2'):
        reader.feed_data(pack_header(MessageType.CHAT, 1) + text)
    reader.feed_eof()

    async def listen(text: str) -> None:
        order.append(f'task {text}')

    async with asyncio.TaskGroup() as tasks:
        async def handle(packet: Packet) -> None:
            text = packet.payload.decode()
            order.append(f'handler {text}')
            tasks.create_task(listen(text))

        with pytest.raises(ConnectionError, match='Server closed'):
            await transport.read_packets(handle)

    assert order == ['handler 1', 'task 1', 'handler 2', 'task 2']


async def test_burst_is_read_without_pauses(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    reader.feed_data((pack_header(MessageType.CHAT, 1) + b'a') * 200)

    # Even a pause of 10 ms after each packet would take 2 seconds.
    async with asyncio.timeout(1):
        packets = await read_until_closed(transport, reader)

    assert len(packets) == 200


async def test_handler_error_ends_loop(
    transport: RoRTransport,
    reader: asyncio.StreamReader
) -> None:
    reader.feed_data(pack_header(MessageType.CHAT, 1) + b'a')

    async def fail(_: Packet) -> None:
        raise ValueError('mine')

    async with asyncio.timeout(5):
        with pytest.raises(ValueError, match='mine'):
            await transport.read_packets(fail)


async def test_send_writes_header_and_payload(
    transport: RoRTransport,
    writer: Mock
) -> None:
    await transport.send(make_chat(b'hello'))

    writer.write.assert_called_once_with(
        pack_header(MessageType.CHAT, 5) + b'hello'
    )
    writer.drain.assert_awaited_once_with()


async def test_sends_wait_for_each_other(
    transport: RoRTransport,
    writer: Mock
) -> None:
    can_drain = asyncio.Event()
    writer.drain.side_effect = can_drain.wait

    async with asyncio.TaskGroup() as tasks:
        for text in (b'1', b'2'):
            tasks.create_task(transport.send(make_chat(text)))
        for _ in range(5):
            await asyncio.sleep(0)
        assert writer.write.call_count == 1
        can_drain.set()

    assert writer.write.call_count == 2


async def test_stalled_send_ends_connection(
    reader: asyncio.StreamReader,
    writer: Mock
) -> None:
    transport = RoRTransport(reader, writer, send_timeout=0.05)

    async def drain() -> None:
        # Like the real writer, which raises the reader's error first
        if (error := reader.exception()) is not None:
            raise error
        await asyncio.Event().wait()

    async def handle(_: Packet) -> None:
        pytest.fail('Nothing was received')

    writer.drain.side_effect = drain

    async with asyncio.timeout(5):
        results = await asyncio.gather(
            transport.read_packets(handle),
            transport.send(make_chat(b'1')),
            transport.send(make_chat(b'2')),
            return_exceptions=True
        )

    for result in results:
        assert isinstance(result, ConnectionError)
        assert str(result) == (
            'Server did not read a message within 0.05 seconds'
        )
    # Only the first send had to wait.
    assert writer.drain.await_count == 2
    writer.transport.abort.assert_called_once_with()


async def test_timeout_of_the_socket_keeps_its_error(
    transport: RoRTransport,
    writer: Mock
) -> None:
    writer.drain.side_effect = TimeoutError('mine')

    with pytest.raises(TimeoutError, match='mine'):
        await transport.send(make_chat(b'hello'))


def test_default_send_timeout(transport: RoRTransport) -> None:
    assert transport._send_timeout == 5


@pytest.mark.parametrize('message_type', [
    MessageType.WELCOME,
    MessageType.USER_INFO,
    MessageType.USER_JOIN,
])
async def test_secrets_are_not_logged(
    transport: RoRTransport,
    reader: asyncio.StreamReader,
    caplog: pytest.LogCaptureFixture,
    message_type: MessageType,
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')
    packet = Packet(message_type, PLAYER_UID, 3, b'hunter2')
    reader.feed_data(pack_header(message_type, 7) + b'hunter2')

    await transport.send(packet)
    assert await read_until_closed(transport, reader) == [packet]

    assert '[SEND]' in caplog.text
    assert '[HEAD]' in caplog.text
    assert 'hunter2' not in caplog.text


async def test_other_payloads_are_logged(
    transport: RoRTransport,
    reader: asyncio.StreamReader,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')
    packet = make_chat(b'hello')
    reader.feed_data(packet.pack())

    await transport.send(packet)
    await read_until_closed(transport, reader)

    assert "payload=b'hello'" in str(packet)
    assert f'[SEND] {packet}' in caplog.messages
    # The type of a received packet is a plain number.
    received = replace(packet, type=int(packet.type))
    assert f'[RECV] {received}' in caplog.messages


async def test_close(transport: RoRTransport, writer: Mock) -> None:
    transport.close()
    writer.close.assert_called_once_with()

    await transport.wait_closed()
    writer.wait_closed.assert_awaited_once_with()
