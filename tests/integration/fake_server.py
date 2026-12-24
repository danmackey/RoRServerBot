"""A scripted RoR server for tests"""

import asyncio
import contextlib
import socket
import struct
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Literal, NamedTuple

from ror_server_bot.ror_bot.enums import AuthStatus, MessageType
from ror_server_bot.ror_bot.models import ServerInfo, UserInfo

BOT_UID = 7
"""The user id that the server assigns to the bot."""

# Signed, because the server uses -1 for its own messages.
_HEADER = struct.Struct('<IiII')

_TIMEOUT = 5.0


class Frame(NamedTuple):
    """A message as it is on the wire

    `type` can be a number that the bot has no `MessageType` for.
    """
    type: int
    payload: bytes = b''
    source: int = 0
    stream_id: int = 0

    def pack(self) -> bytes:
        """Pack the header and the payload"""
        header = _HEADER.pack(
            self.type,
            self.source,
            self.stream_id,
            len(self.payload)
        )
        return header + self.payload


class FakeRoRServer:
    """A server for one bot at a time, which can reconnect

    It answers the handshake by itself. Everything else is up to the test.
    """

    def __init__(self) -> None:
        """Reserve a free port. It refuses connections until `start`."""
        self._socket = socket.socket()
        self._socket.bind(('127.0.0.1', 0))
        self.host: str
        self.port: int
        self.host, self.port = self._socket.getsockname()

        self._server: asyncio.Server | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._received: defaultdict[int, asyncio.Queue[Frame]] = (
            defaultdict(asyncio.Queue)
        )

        self.hello_reply: Frame | None = Frame(
            MessageType.HELLO,
            ServerInfo(server_name='fake', terrain_name='any').pack()
        )
        """The reply to `HELLO`. Set a rejection, or `None` for no reply."""
        self.user_info_reply: Frame | Literal['welcome'] | None = 'welcome'
        """The reply to `USER_INFO`. Set a rejection, or `None` for no
        reply."""

    async def start(self) -> None:
        """Start to accept connections"""
        self._server = await asyncio.start_server(
            self._serve,
            sock=self._socket
        )

    async def stop(self) -> None:
        """Close the connection and stop accepting new ones"""
        if self._server is None:
            self._socket.close()
            return
        self._server.close()
        if self._writer is not None:
            self._writer.close()
        await self._server.wait_closed()

    async def send(self, frame: Frame) -> None:
        """Send a message to the bot"""
        await self.send_bytes(frame.pack())

    async def send_bytes(self, data: bytes) -> None:
        """Send raw bytes to the bot, such as part of a message"""
        assert self._writer is not None, 'The bot has not connected'
        self._writer.write(data)
        await self._writer.drain()

    async def receive(self, message_type: MessageType) -> Frame:
        """Wait for the next message of a type from the bot

        Messages of other types stay available.
        """
        async with asyncio.timeout(_TIMEOUT):
            return await self._received[message_type].get()

    async def _serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter
    ) -> None:
        self._writer = writer
        # The bot can close the connection at any point.
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                header = await reader.readexactly(_HEADER.size)
                message_type, source, stream_id, size = _HEADER.unpack(header)
                payload = await reader.readexactly(size)
                frame = Frame(message_type, payload, source, stream_id)
                self._received[message_type].put_nowait(frame)

                await self._reply(frame)
                if message_type == MessageType.USER_LEAVE:
                    break
        writer.close()

    async def _reply(self, frame: Frame) -> None:
        reply: Frame | None
        if frame.type == MessageType.HELLO:
            reply = self.hello_reply
        elif frame.type == MessageType.USER_INFO:
            reply = (
                self._welcome(frame)
                if self.user_info_reply == 'welcome'
                else self.user_info_reply
            )
        elif frame.type == MessageType.USER_LEAVE:
            reply = Frame(
                MessageType.USER_LEAVE,
                b'disconnected on request',
                source=BOT_UID
            )
        else:
            reply = None
        if reply is not None:
            await self.send(reply)

    @staticmethod
    def _welcome(frame: Frame) -> Frame:
        user_info = UserInfo.from_bytes(frame.payload)
        user_info.unique_id = BOT_UID
        user_info.auth_status = AuthStatus.NONE
        user_info.color_num = 0
        return Frame(
            MessageType.WELCOME,
            user_info.pack(),
            source=BOT_UID
        )


@contextlib.asynccontextmanager
async def connected[T](
    bot: AbstractAsyncContextManager[T]
) -> AsyncIterator[T]:
    """Enter a connection or client, and tolerate the error when it leaves

    The server's answer to `USER_LEAVE` makes the bot raise a
    `ConnectionError`. Errors before the bot leaves are raised as usual.
    Replace this with a plain `async with` when #24 makes leaving clean.
    """
    is_leaving = False
    try:
        async with bot as entered:
            yield entered
            is_leaving = True
    except ExceptionGroup as group:
        _, other_errors = group.split(ConnectionError)
        if not is_leaving or other_errors is not None:
            raise
