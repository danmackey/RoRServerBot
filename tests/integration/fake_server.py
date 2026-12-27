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
_CONNECTED_TIMEOUT = 15.0
_STOP_TIMEOUT = 15.0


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

    It answers the handshake by itself. When the bot sends its first stream
    data, it sends the bot its own user info and stream registrations, like
    the real server. Everything else is up to the test.
    """

    def __init__(self, port: int = 0) -> None:
        """Reserve a port. It refuses connections until `start`.

        :param port: The port, defaults to 0 for any free one.
        :raises OSError: If the port is in use.
        """
        self._socket = socket.socket()
        try:
            self._socket.bind(('127.0.0.1', port))
        except OSError:
            self._socket.close()
            raise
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
        self.bot_auth = AuthStatus.NONE
        """The authentication status that the server gives the bot."""
        self.bot_uid = BOT_UID
        """The uid that the server gives the bot. A real server never gives
        out the same one twice."""
        self.user_info_reply: Frame | Literal['welcome'] | None = 'welcome'
        """The reply to `USER_INFO`. Set a rejection, or `None` for no
        reply."""
        self.follow_ups: dict[int, Frame] = {}
        """What to send in the same write as the reply to a request, by the
        type of the request."""
        self._bot_info: UserInfo

    async def start(self) -> None:
        """Start to accept connections"""
        self._server = await asyncio.start_server(
            self._serve,
            sock=self._socket
        )

    async def stop(self) -> None:
        """Close all connections and stop accepting new ones

        :raises TimeoutError: If a connection stays open.
        """
        if self._server is None:
            self._socket.close()
            return
        self._server.close()
        # The bot can leave an earlier connection open when it reconnects.
        self._server.close_clients()
        async with asyncio.timeout(_STOP_TIMEOUT):
            await self._server.wait_closed()

    async def send(self, frame: Frame) -> None:
        """Send a message to the bot, on its latest connection"""
        await self.send_bytes(frame.pack())

    async def send_bytes(self, data: bytes) -> None:
        """Send raw bytes to the bot, such as part of a message"""
        assert self._writer is not None, 'The bot has not connected'
        self._writer.write(data)
        await self._writer.drain()

    def stop_reading(self) -> None:
        """Leave what the bot sends unread, on its latest connection"""
        self._get_transport().pause_reading()

    def resume_reading(self) -> None:
        """Read what the bot sends again, after `stop_reading`"""
        self._get_transport().resume_reading()

    def _get_transport(self) -> asyncio.Transport:
        assert self._writer is not None, 'The bot has not connected'
        transport = self._writer.transport
        assert isinstance(transport, asyncio.Transport)
        return transport

    async def receive(
        self,
        message_type: MessageType,
        limit: float = _TIMEOUT
    ) -> Frame:
        """Wait for the next message of a type from the bot

        Messages of other types stay available.

        :param message_type: The type to wait for.
        :param limit: The longest wait in seconds, defaults to 5.0.
        :return: The message.
        :raises TimeoutError: If the bot doesn't send one in time.
        """
        async with asyncio.timeout(limit):
            return await self._received[message_type].get()

    def make_bot_info(self) -> Frame:
        """Make the `USER_INFO` about the bot, with the current `bot_auth`

        It has no secrets, so that a test can check that the bot keeps its
        own.
        """
        user_info = self._bot_info.model_copy(update={
            'auth_status': self.bot_auth,
            'user_token': '',
            'server_password': '',
            'client_guid': '',
        })
        return Frame(MessageType.USER_INFO, user_info.pack(), self.bot_uid)

    async def _serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter
    ) -> None:
        self._writer = writer
        registrations: list[Frame] = []
        has_introduced_bot = False
        # The bot can close the connection at any point.
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                header = await reader.readexactly(_HEADER.size)
                message_type, source, stream_id, size = _HEADER.unpack(header)
                payload = await reader.readexactly(size)
                frame = Frame(message_type, payload, source, stream_id)
                self._received[message_type].put_nowait(frame)

                reply = self._get_reply(frame)
                if reply is not None:
                    data = reply.pack()
                    if frame.type in self.follow_ups:
                        data += self.follow_ups[frame.type].pack()
                    writer.write(data)
                    await writer.drain()
                if message_type == MessageType.STREAM_REGISTER:
                    registrations.append(frame)
                elif (
                    message_type in (
                        MessageType.STREAM_DATA,
                        MessageType.STREAM_DATA_DISCARDABLE,
                    )
                    and not has_introduced_bot
                ):
                    has_introduced_bot = True
                    writer.write(self.make_bot_info().pack())
                    for registration in registrations:
                        writer.write(registration.pack())
                    await writer.drain()
                if message_type == MessageType.USER_LEAVE:
                    break
        writer.close()

    def _get_reply(self, frame: Frame) -> Frame | None:
        if frame.type == MessageType.HELLO:
            return self.hello_reply
        if frame.type == MessageType.USER_INFO:
            if self.user_info_reply == 'welcome':
                return self._welcome(frame)
            return self.user_info_reply
        if frame.type == MessageType.USER_LEAVE:
            return Frame(
                MessageType.USER_LEAVE,
                b'disconnected on request',
                source=self.bot_uid
            )
        return None

    def _welcome(self, frame: Frame) -> Frame:
        user_info = UserInfo.from_bytes(frame.payload)
        user_info.unique_id = self.bot_uid
        user_info.auth_status = self.bot_auth
        user_info.color_num = 0
        self._bot_info = user_info
        return Frame(
            MessageType.WELCOME,
            user_info.pack(),
            source=self.bot_uid
        )


@contextlib.asynccontextmanager
async def connected[T](
    bot: AbstractAsyncContextManager[T]
) -> AsyncIterator[T]:
    """Enter a connection or client, with a time limit for the whole block

    Without the limit, a handshake or an exit that breaks would hang the run
    instead of failing the test.
    """
    async with asyncio.timeout(_CONNECTED_TIMEOUT), bot as entered:
        yield entered
