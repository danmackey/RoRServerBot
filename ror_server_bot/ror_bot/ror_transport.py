import asyncio
import logging
import struct
from collections.abc import Awaitable, Callable
from typing import NoReturn, Self

from ror_server_bot import RORNET_MAX_MESSAGE_LENGTH

from .models.packets import Packet

logger = logging.getLogger(__name__)


class RoRTransport:
    """Sends and receives packets over one connection to a server."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        send_timeout: float = 5.0
    ) -> None:
        """Create a transport from streams that are already open.

        :param reader: The stream to read packets from.
        :param writer: The stream to write packets to.
        :param send_timeout: The time, in seconds, that a send can wait for
        the write buffer to empty, defaults to 5.0. A connection that is too
        slow for what the bot sends fails too, not only one that stalled.
        """
        self._reader = reader
        self._writer = writer
        self._send_timeout = send_timeout
        self._writer_lock = asyncio.Lock()

    @classmethod
    async def connect(cls, host: str, port: int) -> Self:
        """Open a socket to a server.

        :param host: The IP address of the server.
        :param port: The port the server is running on.
        :return: The transport for the new connection.
        :raises OSError: If the connection fails.
        """
        return cls(*await asyncio.open_connection(host, port))

    async def send(self, packet: Packet) -> None:
        """Send a packet to the server. A send that times out ends the
        connection, so `read_packets` fails too.

        :param packet: The packet to send.
        :raises ConnectionError: If the server doesn't read fast enough.
        :raises OSError: If the connection is lost.
        """
        async with self._writer_lock:
            logger.debug('[SEND] %s', packet)

            data = packet.pack()

            if not packet.has_secrets:
                logger.debug('[SEND] %s', data)

            self._writer.write(data)
            try:
                async with asyncio.timeout(self._send_timeout) as timeout:
                    await self._writer.drain()
            except TimeoutError as exc:
                if not timeout.expired():
                    raise  # The operating system gave up on the connection.

                error = ConnectionError(
                    'Server did not read a message within '
                    f'{self._send_timeout} seconds'
                )
                # The reader and the senders in the queue raise this too. The
                # caller can be a listener, whose error is only logged.
                self._reader.set_exception(error)
                # `close` would wait until the server reads the rest.
                self._writer.transport.abort()
                raise error from exc

    async def read_packets(
        self,
        handler: Callable[[Packet], Awaitable[None]]
    ) -> NoReturn:
        """Read packets until the connection ends.

        :param handler: Called with each packet. The next packet isn't read
        until it finishes, and an error that it raises ends the loop.
        :raises ConnectionError: If the server closes the connection or
        sends an oversized message.
        """
        header_format = Packet.HEADER_FORMAT
        header_size = struct.calcsize(header_format)
        while True:
            header = await self._read(header_size)

            logger.debug('[HEAD] %s', header)

            message_type, source, stream_id, size = struct.unpack(
                header_format,
                header
            )

            if size > RORNET_MAX_MESSAGE_LENGTH:
                raise ConnectionError(
                    f'Server sent an oversized message: type={message_type} '
                    f'size={size} max={RORNET_MAX_MESSAGE_LENGTH}'
                )

            payload = await self._read(size)

            packet = Packet(message_type, source, stream_id, payload)

            if not packet.has_secrets:
                logger.debug('[RECV] %s', payload)

            await handler(packet)

            # Reading buffered data doesn't yield, so a burst of packets
            # would hold up the heartbeat and the event listeners.
            await asyncio.sleep(0)

    async def _read(self, size: int) -> bytes:
        """Read an exact number of bytes from the server.

        :param size: The number of bytes to read.
        :return: The bytes.
        :raises ConnectionError: If the server closes the connection
        first.
        """
        try:
            return await self._reader.readexactly(size)
        except asyncio.IncompleteReadError as exc:
            raise ConnectionError('Server closed the connection') from exc

    def close(self) -> None:
        """Start to close the socket."""
        self._writer.close()

    def abort(self) -> None:
        """Close the socket now, without sending what is still in the write
        buffer. This ends a send or a `wait_closed` that is waiting."""
        self._writer.transport.abort()

    async def wait_closed(self) -> None:
        """Wait until the socket is closed.

        :raises OSError: If the connection was already lost.
        """
        await self._writer.wait_closed()
