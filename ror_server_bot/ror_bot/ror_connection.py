import asyncio
import contextlib
import functools
import hashlib
import logging
import math
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import overload, Self

from pyee.asyncio import AsyncIOEventEmitter

from ror_server_bot import RORNET_MAX_PAYLOAD_LENGTH, RORNET_VERSION

from .bot_character import BotCharacter
from .chat import cut_text
from .enums import (
    ActorStreamStatus,
    AuthStatus,
    MessageType,
    RoRClientEvent,
    StreamType,
)
from .events import (
    ChatEvent,
    Event,
    FrameStepEvent,
    GameCmdEvent,
    ListenerResult,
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
from .models import (
    ActorStreamData,
    ActorStreamRegister,
    CharacterAttachStreamData,
    CharacterDetachStreamData,
    CharacterPositionStreamData,
    CharacterStreamRegister,
    ChatStreamRegister,
    Packet,
    ServerInfo,
    stream_data_factory,
    stream_register_factory,
    StreamData,
    StreamRegister,
    UserInfo,
    Vector3,
)
from .models.messages import pack_text_struct
from .packet_handlers import get_packet_handlers, handles
from .ror_transport import RoRTransport
from .unreadable_packets import UnreadablePacketLog
from .user import StreamNotFoundError
from .user_registry import UserNotFoundError, UserRegistry

logger = logging.getLogger(__name__)

CLIENT_NAME = 'bot'
"""The name of the client program that the bot tells the server."""

CLIENT_VERSION = '2022.12'
"""The version of the client program that the bot tells the server."""

LEAVE_TIMEOUT_SEC = 3.0
"""The longest time to wait for the server when the bot leaves."""

SERVER_UID = -1
"""The source of the server's own messages. It isn't a user, so don't look
it up as one."""


def hash_secret(secret: str) -> str:
    """Encodes a password or a user token in the form that the game sends.

    :param secret: The plain text, which can be empty.
    :return: The SHA-1 hash of the text in uppercase hex.
    """
    return hashlib.sha1(secret.encode()).hexdigest().upper()  # noqa: S324


class ConnectionRejectedError(ConnectionError):
    """Raised when the server refuses to let the client join."""


class ServerFullError(ConnectionRejectedError):
    """Raised when the server has no room for the client. Unlike the other
    rejections, this one can end by itself."""


@dataclass(frozen=True)
class _Listener:
    """A listener as the emitter calls it, which reports its own errors.
    pyee's reports don't say which listener failed.

    Two of them are equal if they are for the same event and function, so the
    emitter can find the one to remove.
    """

    event: str
    function: Callable
    on_error: Callable[[str, str, BaseException], None]

    @property
    def name(self) -> str:
        """The name of the function, with its class."""
        try:
            return self.function.__qualname__
        except AttributeError:  # such as a `functools.partial`
            return type(self.function).__qualname__

    def __call__(self, event: Event) -> asyncio.Task[None] | None:
        """Call the function, and run a coroutine as a task.

        :param event: The event.
        :return: The task, which the emitter keeps until it's done.
        """
        try:
            result = self.function(event)
            if not asyncio.iscoroutine(result):
                return None
            task = asyncio.create_task(result)
        except Exception as exc:
            self.on_error(self.event, self.name, exc)
            return None
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self.on_error(self.event, self.name, error)


class RoRConnection:
    """A connection to a server: the handshake, the packet handlers, and the
    events that they emit. Use it with the `async with` statement.

    For example:
    ```
    >>> async with RoRConnection(...) as conn:
    >>>     await conn.send_chat('Hello World!')
    ```
    """

    STABLE_FPS = 20

    def __init__(
        self,
        *,
        username: str,
        user_token: str,
        password: str,
        host: str,
        port: int,
        language: str = 'en_US',
        heartbeat_interval: float = 1.0,
        handshake_timeout: float = 5.0,
        spawn_position: Vector3 | None = None,
        spawn_rotation: float = 0.0
    ) -> None:
        """Creates a connection, without connecting yet.

        :param username: The username to connect with.
        :param user_token: The user token to connect with in plain text.
        :param password: The password to the server in plain text.
        :param host: The IP address of the server.
        :param port: The port the server is running on.
        :param language: The language to connect with, defaults to `en_US`,
        in the form that the game sends.
        :param heartbeat_interval: The interval, in seconds, to send
        heartbeat packets to the server, defaults to 1.0.
        :param handshake_timeout: The time, in seconds, to wait for each
        of the server's replies while connecting, defaults to 5.0.
        :param spawn_position: The position that the bot starts at, in
        meters, defaults to the origin.
        :param spawn_rotation: The rotation that the bot starts with, in
        radians, defaults to 0.0.
        """
        self.character: BotCharacter
        """The bot's own character. Each connection has a new one."""

        self._connect_time: datetime
        self._joined_at: float
        """The `time.monotonic()` when the client joined."""

        self._transport: RoRTransport
        self._task_group: asyncio.TaskGroup
        self._reader_task: asyncio.Task
        self._heartbeat_task: asyncio.Task
        self._frame_step_task: asyncio.Task

        self._host = host
        self._port = port
        self._password = hash_secret(password)

        self._heartbeat_interval = heartbeat_interval
        self._handshake_timeout = handshake_timeout
        self._spawn_position = spawn_position or Vector3()
        self._spawn_rotation = spawn_rotation
        self._pending_replies: dict[MessageType, asyncio.Future[None]] = {}

        self.users = UserRegistry()
        """The users on the server, including the client. It's empty while
        the client isn't connected, and keeps the statistics."""

        self._unreadable_packets = UnreadablePacketLog()

        self._event_emitter = AsyncIOEventEmitter()
        # The emitter also reports the error of a task here, and raises it if
        # nothing listens. `_Listener` has already reported it.
        self._event_emitter.add_listener('error', lambda _: None)
        self._event_emitter.add_listener('new_listener', self._new_listener)

        self._requested_user_info = UserInfo(
            auth_status=AuthStatus.BOT,
            slot_num=-2,
            username=username,
            user_token=hash_secret(user_token),
            server_password=self._password,
            language=language,
            client_name=CLIENT_NAME,
            client_version=CLIENT_VERSION,
            client_guid='',
            session_type='bot',
            session_options='',
        )

        self._reset()

    def _reset(self) -> None:
        """Forget what an earlier connection attempt left behind."""
        self._net_quality = 0
        self._stream_id = 10  # stream ids under 10 are reserved
        self._is_connected = False
        self._server_info: ServerInfo | None = None
        self._unique_id = 0  # the server assigns it

    @property
    def auth_status(self) -> AuthStatus:
        """Gets the client's authentication status, which the server can
        change at any time. It's `NONE` until the client has joined."""
        user = self.users.get(self.unique_id)
        return AuthStatus.NONE if user is None else user.auth_status

    @property
    def is_connected(self) -> bool:
        """Gets if the client is connected to the server."""
        return self._is_connected

    @property
    def connect_time(self) -> datetime:
        """Gets the time the client connected to the server."""
        return self._connect_time

    @property
    def address(self) -> str:
        """Gets the address of the server."""
        return f'{self._host}:{self._port}'

    @property
    def unique_id(self) -> int:
        """Gets the unique id of the client."""
        return self._unique_id

    @property
    def character_sid(self) -> int:
        """Gets the stream id of the character stream."""
        return self.users[self.unique_id].character_stream_id

    @property
    def chat_sid(self) -> int:
        """Gets the stream id of the chat stream."""
        return self.users[self.unique_id].chat_stream_id

    @property
    def user_count(self) -> int:
        """Gets the number of users, without the client."""
        return sum(uid != self.unique_id for uid in self.users)

    async def __aenter__(self) -> Self:
        """Connects to the server. This can be called again after an
        attempt that failed.

        :return: The connected RoRConnection object.
        """
        self._reset()

        logger.info('Connecting to %s', self.address)

        self._transport = await RoRTransport.connect(self._host, self._port)

        self._task_group = asyncio.TaskGroup()
        await self._task_group.__aenter__()

        logger.info('Starting reader loop')

        self._reader_task = self._task_group.create_task(
            self._reader_loop(),
            name=self._reader_loop.__name__
        )

        try:
            await self._send_hello()

            await self._send_welcome()

            await self._register_streams()
        except BaseException:
            await self._abandon_attempt()
            raise

        self._connect_time = datetime.now()
        self._joined_at = time.monotonic()

        self._is_connected = True

        logger.info('Starting heartbeat loop')

        self._heartbeat_task = self._task_group.create_task(
            self.character.heartbeat_loop(self._heartbeat_interval),
            name=self.character.heartbeat_loop.__name__
        )

        logger.info('Starting frame step loop')

        self._frame_step_task = self._task_group.create_task(
            self._frame_step_loop(),
            name=self._frame_step_loop.__name__
        )

        return self

    async def _abandon_attempt(self) -> None:
        """Stop the reader loop and close the socket after a handshake
        that failed.

        :raises Exception: The reader loop's own error, if it failed. The
        handshake only sees that as a cancellation.
        """
        self._reader_task.cancel()
        self._unreadable_packets.close()
        self._transport.close()
        self.users.clear()

        try:
            await self._task_group.__aexit__(None, None, None)
        except BaseExceptionGroup as group:
            # The reader loop is the only task at this point.
            error = group.exceptions[0]
            raise error from error.__cause__

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Disconnects from the server. This does nothing if the client
        isn't connected, such as after an attempt that failed.

        :param exc_type: The exception type.
        :param exc_val: The exception.
        :param exc_tb: The traceback.
        :raises ExceptionGroup: If one of the connection's tasks failed,
        or the exception isn't a cancellation.
        """
        if not self._is_connected:
            return

        logger.info('Disconnecting from %s', self.address)

        # The server answers USER_LEAVE, and the reader loop would raise that
        # as an error.
        self._reader_task.cancel()
        self._heartbeat_task.cancel()
        self._frame_step_task.cancel()
        self._unreadable_packets.close()
        # The emitter's own cancel() forgets the listeners, so that nothing
        # could wait for them.
        for listener in self._event_emitter._waiting:
            listener.cancel()

        # A server that doesn't read would hold up both the send and the
        # close, which waits until the write buffer is empty.
        abort_timer = asyncio.get_running_loop().call_later(
            LEAVE_TIMEOUT_SEC,
            self._transport.abort
        )
        try:
            with contextlib.suppress(OSError):
                await self.send(
                    MessageType.USER_LEAVE,
                    stream_id=self._stream_id
                )
        finally:
            self._is_connected = False
            self._transport.close()
            # Not at the next attempt, which can be minutes away.
            self.users.clear()
            try:
                await self._event_emitter.wait_for_complete()
                with contextlib.suppress(OSError):
                    await self._transport.wait_closed()
            finally:
                abort_timer.cancel()
                # This comes last, because a cancellation at a later await
                # would replace the errors that it raises.
                try:
                    await self._task_group.__aexit__(exc_type, exc_val, exc_tb)
                except BaseExceptionGroup as group:
                    self._log_failure(group, exc_val)
                    raise

    def _log_failure(
        self,
        group: BaseExceptionGroup,
        block_error: BaseException | None
    ) -> None:
        """Log why the connection ended, if one of its tasks failed.

        :param group: The errors from the task group.
        :param block_error: The error that the caller's block raised. It
        isn't logged, because it didn't come from the connection.
        """
        errors = [exc for exc in group.exceptions if exc is not block_error]
        # A rejection is already in the log.
        if errors and not any(
            isinstance(exc, ConnectionRejectedError) for exc in errors
        ):
            # Several tasks can notice the same drop. The first is the cause.
            # It can quote the server, and a log file that isn't UTF-8 would
            # lose a line with characters that it can't encode.
            logger.error('Connection to %s ended: %a', self.address, errors[0])

    async def _send_hello(self) -> None:
        logger.info('Sending Hello Message')

        self._server_info = None

        await self._send_and_wait(
            MessageType.HELLO,
            RORNET_VERSION.encode(),
            reply_type=MessageType.HELLO
        )

    async def _send_welcome(self) -> None:
        logger.info('Sending User Info: %s', self._requested_user_info)

        await self._send_and_wait(
            MessageType.USER_INFO,
            self._requested_user_info.pack(),
            reply_type=MessageType.WELCOME
        )

    async def _send_and_wait(
        self,
        message_type: MessageType,
        payload: bytes,
        reply_type: MessageType
    ) -> None:
        """Send a handshake packet and wait until its reply is handled.

        :param message_type: The type of the packet to send.
        :param payload: The payload of the packet to send.
        :param reply_type: The type of the reply that accepts the client.
        :raises ConnectionRejectedError: If the server rejects the
        client.
        :raises ConnectionError: If the server doesn't reply in time.
        """
        reply: asyncio.Future[None] = asyncio.Future()
        self._pending_replies[reply_type] = reply
        try:
            async with asyncio.timeout(self._handshake_timeout):
                await self.send(
                    message_type,
                    payload,
                    stream_id=self._stream_id
                )
                await reply
        except BaseException as exc:
            # If the reader failed later, such as when the server closes the
            # connection, the task group would cancel the caller.
            self._reader_task.cancel()
            if isinstance(exc, TimeoutError):
                raise ConnectionError(
                    f'Server did not reply to {message_type.name} within '
                    f'{self._handshake_timeout} seconds'
                ) from exc
            raise
        finally:
            del self._pending_replies[reply_type]

    def _accept(self, reply_type: MessageType) -> None:
        """Tell the handshake that the server sent the expected reply.

        :param reply_type: The type of the reply.
        """
        reply = self._pending_replies.get(reply_type)
        if reply is not None and not reply.done():
            reply.set_result(None)

    def _reject(
        self,
        reason: str,
        error_type: type[ConnectionRejectedError] = ConnectionRejectedError
    ) -> None:
        """Log that the server rejected the client, and fail the handshake.

        :param reason: The reason for the rejection.
        :param error_type: The class of the error.
        :raises ConnectionRejectedError: If no handshake is waiting for a
        reply.
        """
        # Not every caller gets to see the error, such as one that is being
        # cancelled.
        logger.error('Rejected by %s: %s', self.address, reason)

        error = error_type(reason)
        pending = [
            reply for reply in self._pending_replies.values()
            if not reply.done()
        ]
        if not pending:
            raise error
        for reply in pending:
            reply.set_exception(error)

    async def _register_streams(self) -> None:
        chat_stream_reg = ChatStreamRegister(
            type=StreamType.CHAT,
            status=0,
            origin_source_id=self.unique_id,
            origin_stream_id=self._stream_id,
            name='chat',
            reg_data='0',
        )
        logger.info('Sending Chat Stream Register: %s', chat_stream_reg)

        await self.register_stream(chat_stream_reg)

        char_stream_reg = CharacterStreamRegister(
            type=StreamType.CHARACTER,
            status=0,
            origin_source_id=self.unique_id,
            origin_stream_id=self._stream_id,
            name='default',
            reg_data=b'\x02',
        )

        logger.info('Sending Character Stream Register: %s', char_stream_reg)

        character_sid = await self.register_stream(char_stream_reg)

        user = self.users[self.unique_id]
        # The bot is never in a vehicle.
        user.set_current_stream(self.unique_id, character_sid)

        self.character = BotCharacter(
            user.get_stream(character_sid),
            self.send_stream_data,
            position=self._spawn_position,
            rotation=self._spawn_rotation
        )

    async def _reader_loop(self) -> None:
        """The main reader loop. Handles packets sent by the server.

        This function should not be called directly.

        :raises ConnectionError: If the server closes the connection,
        rejects the client, or sends an oversized message.
        """
        await self._transport.read_packets(self._handle_packet)

    async def _handle_packet(self, packet: Packet) -> None:
        """Call the handler of a packet, and skip the packet if that fails.

        :param packet: The packet to handle.
        :raises ConnectionError: If the server rejects or disconnects
        the client, or the connection fails.
        """
        handler = _PACKET_HANDLERS.get(packet.type)
        if handler is None:
            is_known = packet.type in MessageType
            logger.log(
                logging.DEBUG if is_known else logging.WARNING,
                '[PCKT] Skipped %s type=%d uid=%d sid=%d size=%d',
                'unhandled' if is_known else 'unknown',
                packet.type,
                packet.source,
                packet.stream_id,
                len(packet.payload)
            )
            return

        try:
            await handler(self, packet)
        except ConnectionError:
            raise
        except (UserNotFoundError, StreamNotFoundError) as exc:
            # This is normal just after joining, while the server is still
            # sending the users and their streams.
            logger.debug(
                '[PCKT] Skipped type=%d uid=%d sid=%d: %r',
                packet.type,
                packet.source,
                packet.stream_id,
                exc
            )
        except (struct.error, ValueError) as exc:
            # This includes pydantic's `ValidationError`.
            self._unreadable_packets.add(packet, exc)
        except Exception:
            logger.exception(
                '[PCKT] Skipped type=%d uid=%d sid=%d size=%d',
                packet.type,
                packet.source,
                packet.stream_id,
                len(packet.payload)
            )

    async def _frame_step_loop(self) -> None:
        """Send frame_step events at a stable rate."""
        prev_time = time.monotonic()
        while True:
            await asyncio.sleep(1 / self.STABLE_FPS)

            curr_time = time.monotonic()
            delta = curr_time - prev_time
            prev_time = curr_time

            self._emit(FrameStepEvent(delta))

    async def send(
        self,
        message_type: MessageType,
        payload: bytes = b'',
        *,
        stream_id: int
    ) -> None:
        """Sends a message to the server as the client.

        :param message_type: The type of the message.
        :param payload: The payload of the message, defaults to b''.
        :param stream_id: The id of the stream that the message is for.
        """
        await self._transport.send(
            Packet(message_type, self.unique_id, stream_id, payload)
        )

    @handles(MessageType.HELLO)
    async def _on_hello(self, packet: Packet) -> None:
        self._server_info = ServerInfo.from_bytes(packet.payload)
        logger.info('Received Server Info: %s', self._server_info)
        self._accept(MessageType.HELLO)

    @handles(MessageType.WELCOME)
    async def _on_welcome(self, packet: Packet) -> None:
        user_info = UserInfo.from_bytes(packet.payload)
        logger.info('Received User Info: %s', user_info)
        self.users.add(user_info, is_bot=True)
        self._unique_id = user_info.unique_id
        self._accept(MessageType.WELCOME)

    @handles(MessageType.SERVER_FULL)
    async def _on_server_full(self, _: Packet) -> None:
        self._reject('Server is full', ServerFullError)

    @handles(MessageType.WRONG_PASSWORD)
    async def _on_wrong_password(self, _: Packet) -> None:
        self._reject('Wrong password')

    @handles(MessageType.WRONG_VERSION, MessageType.WRONG_VERSION_LEGACY)
    async def _on_wrong_version(self, _: Packet) -> None:
        self._reject('Wrong version')

    @handles(MessageType.BANNED)
    async def _on_banned(self, _: Packet) -> None:
        self._reject('RoR Client is banned')

    @handles(MessageType.NO_RANK)
    async def _on_no_rank(self, _: Packet) -> None:
        self._reject('Server requires a ranked user token')

    @handles(MessageType.NET_QUALITY)
    async def _on_net_quality(self, packet: Packet) -> None:
        prev_nq = self._net_quality

        curr_nq, *_ = struct.unpack('<i', packet.payload)

        if not isinstance(curr_nq, int):
            raise TypeError(
                'Expected net_quality to be an int, got '
                f'{type(curr_nq)}'
            )

        net_quality_changed = prev_nq != curr_nq

        logger.debug(
            '[NETQ] uid=%d net_quality=(%d -> %d) changed=%s',
            packet.source,
            prev_nq,
            curr_nq,
            net_quality_changed
        )

        self._net_quality = curr_nq

        if net_quality_changed:
            self._emit(NetQualityEvent(curr_nq))

    @handles(MessageType.USER_JOIN)
    async def _on_user_join(self, packet: Packet) -> None:
        if packet.source == self.unique_id:
            return

        user_info = UserInfo.from_bytes(packet.payload)

        logger.info(
            'User %r with uid %d joined the server',
            user_info.username,
            packet.source
        )

        self.users.add(user_info)

        self._emit(UserJoinEvent(packet.source, user_info))

    @handles(MessageType.USER_INFO)
    async def _on_user_info(self, packet: Packet) -> None:
        user_info = UserInfo.from_bytes(packet.payload)
        is_own = packet.source == self.unique_id

        if is_own:
            # The server blanks the token in the info that it sends later.
            user_info.user_token = self._requested_user_info.user_token
            user_info.server_password = (
                self._requested_user_info.server_password
            )

        self.users.update(user_info)

        logger.info(
            'Recieved user info from user %r uid=%d',
            self.users[packet.source].username,
            packet.source
        )

        if not is_own:
            self._emit(UserInfoEvent(packet.source, user_info))

    @handles(MessageType.USER_LEAVE)
    async def _on_user_leave(self, packet: Packet) -> None:
        # The server cuts long reasons, which can split a character.
        reason = packet.payload.decode(errors='replace')

        if packet.source == self.unique_id:
            logger.info('[USER] Disconnected with reason: %r', reason)
            raise ConnectionError(
                f'Disconnected from the server: {reason!r}'
            )

        user = self.users[packet.source]

        logger.info(
            'User %r with uid %d left with reason: %r',
            user.username,
            packet.source,
            reason
        )

        self.users.delete(packet.source)

        self._emit(UserLeaveEvent(packet.source, user))

    @handles(MessageType.CHAT, MessageType.PRIVATE_CHAT)
    async def _on_chat(self, packet: Packet) -> None:
        message = packet.payload.split(b'\x00', 1)[0].decode(
            errors='replace'
        )

        if packet.source != self.unique_id:
            logger.info(
                '[%s] from_uid=%d message=%r',
                'CHAT' if packet.type == MessageType.CHAT else 'PRIV',
                packet.source,
                message
            )

        if message and packet.source != self.unique_id:
            event_type = (
                ChatEvent
                if packet.type == MessageType.CHAT
                else PrivateChatEvent
            )
            self._emit(event_type(packet.source, message))

    @handles(MessageType.GAME_CMD)
    async def _on_game_cmd(self, packet: Packet) -> None:
        if packet.source == self.unique_id:
            return

        game_cmd = packet.payload.split(b'\x00', 1)[0].decode(
            errors='replace'
        )

        logger.debug(
            '[GCMD] [RECV] from_uid=%d cmd=%r',
            packet.source,
            game_cmd
        )

        if game_cmd:
            self._emit(GameCmdEvent(packet.source, game_cmd))

    @handles(MessageType.STREAM_REGISTER)
    async def _on_stream_register(self, packet: Packet) -> None:
        # The server sends the bot's own registrations back. The bot already
        # has these streams, and their position and rotation.
        if packet.source == self.unique_id:
            return

        register = stream_register_factory(packet.payload)

        # The server doesn't check the origin. Another player could use it
        # to replace the bot's own streams.
        if register.origin_source_id != packet.source:
            raise ValueError(
                f'Stream belongs to another user: {register.origin_source_id}'
            )

        # Stream data and unregister use the id in the header.
        if register.origin_stream_id != packet.stream_id:
            raise ValueError(
                f'Stream id differs from the header: '
                f'{register.origin_stream_id}'
            )

        user = self.users[packet.source]
        stream = user.add_stream(register)

        logger.info(
            'User %r with uid=%d registered a new %s stream with sid=%d',
            user.username,
            packet.source,
            register.type.name.lower(),
            register.origin_stream_id
        )

        if register.type is StreamType.ACTOR:
            await self.reply_to_actor_stream_register(
                register,
                status=ActorStreamStatus.SUCCESS
            )

        self._emit(StreamRegisterEvent(packet.source, stream))

    @handles(MessageType.STREAM_REGISTER_RESULT)
    async def _on_stream_register_result(self, packet: Packet) -> None:
        register = stream_register_factory(packet.payload)

        logger.info(
            'User %r with uid=%d has registered a %s stream with sid=%d',
            self.users[packet.source].username,
            packet.source,
            register.type.name.lower(),
            register.origin_stream_id
        )

        self._emit(StreamRegisterResultEvent(packet.source, register))

    @handles(MessageType.STREAM_DATA)
    async def _on_stream_data(self, packet: Packet) -> None:
        if packet.source == self.unique_id:
            return

        user = self.users[packet.source]
        stream = user.get_stream(packet.stream_id)
        register = stream.register

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                'User %r with uid=%d sent data for %s stream with sid=%d',
                user.username,
                packet.source,
                register.type.name.lower(),
                register.origin_stream_id
            )

        stream_data: StreamData | None = None
        if register.type in (StreamType.CHARACTER, StreamType.ACTOR):
            stream_data = stream_data_factory(register.type, packet.payload)
            if isinstance(stream_data, CharacterPositionStreamData):
                user.set_rotation(packet.stream_id, stream_data.rotation)

            if isinstance(
                stream_data,
                CharacterPositionStreamData | ActorStreamData
            ):
                user.set_position(packet.stream_id, stream_data.position)

            if isinstance(stream_data, CharacterAttachStreamData):
                user.set_current_stream(
                    stream_data.source_id,
                    stream_data.stream_id
                )
            elif (
                isinstance(
                    stream_data,
                    CharacterPositionStreamData | CharacterDetachStreamData
                )
                # Players also send the data of vehicles that they aren't
                # in. It's only a hint about a player who got into one
                # before the bot joined.
                or user.current_stream is None
            ):
                user.set_current_stream(packet.source, packet.stream_id)
            logger.debug('[STREAM] stream_data=%r', stream_data)
        elif register.type in (StreamType.CHAT, StreamType.AI):
            stream_data = None
        else:
            raise ValueError(f'Unknown stream type: {register.type!r}')

        self._emit(StreamDataEvent(packet.source, stream, stream_data))

    @handles(MessageType.STREAM_UNREGISTER)
    async def _on_stream_unregister(self, packet: Packet) -> None:
        user = self.users[packet.source]
        user.delete_stream(packet.stream_id)

        logger.info(
            'User %r with uid=%d unregistered a stream with sid=%d',
            user.username,
            packet.source,
            packet.stream_id
        )

        self._emit(StreamUnregisterEvent(packet.source, packet.stream_id))

    def _new_listener(self, event: str, listener: _Listener) -> None:
        """Handles new listener events.

        :param event: The event that was added.
        :param listener: The listener that was added.
        """
        logger.debug(
            '[EVENT] event=%r new_listener=%r',
            event,
            listener.name
        )

    def _error(self, event: str, listener: str, error: BaseException) -> None:
        """Log the error of a listener.

        :param event: The name of the event that the listener got.
        :param listener: The name of the listener.
        :param error: The error that the listener raised.
        """
        logger.error(
            '[EVENT] error=%r event=%r listener=%r',
            error,
            event,
            listener,
            exc_info=error
        )

    def _emit(self, event: Event) -> None:
        """Emit an event on the event emitter.

        :param event: The event to emit.
        """
        name = event.type.value
        if (
            # we do not need to log every frame_step event emit
            event.type is not RoRClientEvent.FRAME_STEP
            and logger.isEnabledFor(logging.DEBUG)
        ):
            logger.debug(
                '[EMIT] event=%r listeners=%d',
                name,
                len(self._event_emitter.listeners(name))
            )
        self._event_emitter.emit(name, event)

    @overload
    def on[EventT: Event, ResultT: ListenerResult](
        self,
        event_type: type[EventT],
        listener: None = None
    ) -> Callable[
        [Callable[[EventT], ResultT]],
        Callable[[EventT], ResultT]
    ]: ...

    @overload
    def on[EventT: Event, ResultT: ListenerResult](
        self,
        event_type: type[EventT],
        listener: Callable[[EventT], ResultT]
    ) -> Callable[[EventT], ResultT]: ...

    def on(
        self,
        event_type: type[Event],
        listener: Callable | None = None
    ) -> Callable:
        """Decorator to register an event handler on the event emitter.

        :param event_type: The class of the events to listen for.
        :param listener: The listener to register. It takes the event.
        :return: The listener, or a decorator if no listener was given.
        """
        if listener is None:
            return functools.partial(self.on, event_type)
        name = event_type.type.value
        self._event_emitter.add_listener(
            name,
            _Listener(name, listener, self._error)
        )
        return listener

    @overload
    def once[EventT: Event, ResultT: ListenerResult](
        self,
        event_type: type[EventT],
        listener: None = None
    ) -> Callable[
        [Callable[[EventT], ResultT]],
        Callable[[EventT], ResultT]
    ]: ...

    @overload
    def once[EventT: Event, ResultT: ListenerResult](
        self,
        event_type: type[EventT],
        listener: Callable[[EventT], ResultT]
    ) -> Callable[[EventT], ResultT]: ...

    def once(
        self,
        event_type: type[Event],
        listener: Callable | None = None
    ) -> Callable:
        """Decorator to register a one-time event handler on the event
        emitter.

        :param event_type: The class of the event to listen for.
        :param listener: The listener to register. It takes the event.
        :return: The listener, or a decorator if no listener was given.
        """
        if listener is None:
            return functools.partial(self.once, event_type)
        name = event_type.type.value
        self._event_emitter.once(name, _Listener(name, listener, self._error))
        return listener

    def remove_listener[EventT: Event](
        self,
        event_type: type[EventT],
        listener: Callable[[EventT], ListenerResult]
    ) -> None:
        """Removes an event handler from the event emitter.

        :param event_type: The class of the events that the handler is for.
        :param listener: The listener to remove.
        """
        name = event_type.type.value
        registered = _Listener(name, listener, self._error)
        logger.debug(
            '[EVENT] event=%r remove_listener=%r',
            name,
            registered.name
        )
        self._event_emitter.remove_listener(name, registered)

    async def register_stream(self, stream: StreamRegister) -> int:
        """Registers a stream with the server as the client.

        :param stream: The stream being registered.
        :return: The stream id of the stream.
        """
        # Another stream can be registered while this one is being sent.
        stream_id = self._stream_id
        self._stream_id += 1

        stream.origin_source_id = self.unique_id
        stream.origin_stream_id = stream_id

        if isinstance(stream, ActorStreamRegister):
            stream.timestamp = -1

        await self.send(
            MessageType.STREAM_REGISTER,
            stream.pack(),
            stream_id=stream_id
        )

        self.users[self.unique_id].add_stream(stream)

        return stream_id

    async def unregister_stream(self, stream_id: int) -> None:
        """Unregisters a stream with the server as the client.

        :param stream_id: The stream id of the stream to unregister.
        """
        await self.send(MessageType.STREAM_UNREGISTER, stream_id=stream_id)

    async def reply_to_actor_stream_register(
        self,
        stream: ActorStreamRegister,
        status: ActorStreamStatus
    ) -> None:
        """Replies to an actor stream register request. This will
        determine what upstream arrow will be displayed on the client.

        :param stream: The stream to reply to.
        :param status: The status to reply with.
        """
        stream.status = status
        await self.send(
            MessageType.STREAM_REGISTER_RESULT,
            stream.pack(),
            stream_id=stream.origin_stream_id
        )

    async def send_stream_data(
        self,
        sid: int,
        stream_data: StreamData
    ) -> None:
        """Sends stream data to the server.

        Positions and actor frames are discardable, as in the game: the
        server can replace one that it still has to pass on with a newer one.

        :param sid: The stream id of the stream to send data to.
        :param stream_data: The stream data to send.
        """
        is_discardable = isinstance(
            stream_data,
            CharacterPositionStreamData | ActorStreamData
        )
        await self.send(
            MessageType.STREAM_DATA_DISCARDABLE
            if is_discardable
            else MessageType.STREAM_DATA,
            stream_data.pack(),
            stream_id=sid
        )

    async def send_actor_stream_data(
        self,
        sid: int,
        stream_data: ActorStreamData,
        recalculate_time: bool = True
    ) -> None:
        """Send actor stream data to the server.

        :param sid: The stream ID.
        :param stream_data: The stream data to send.
        :param recalculate_time: Whether to replace the timestamp of the
        stream data with the time since the client joined.
        """
        if recalculate_time:
            time_ms = math.floor((time.monotonic() - self._joined_at) * 1000)
            # The field is an int32, which is full after 24.8 days. Restart at
            # 0, because the game never plays frames with a negative time.
            stream_data.time = time_ms & 0x7FFFFFFF
        # A player can be a passenger in the bot's vehicle.
        # `User.set_position` would count the distance as the bot's.
        stream = self.users[self.unique_id].get_stream(sid)
        stream.position = stream_data.position
        await self.send_stream_data(sid, stream_data)

    async def send_chat(self, message: str) -> None:
        """Sends a message to the game chat.

        :param message: The message to send. It's cut after the last
        whole character that fits in `RORNET_MAX_PAYLOAD_LENGTH`.
        """
        logger.info('[CHAT] message=%r', message)

        cut_message = cut_text(message, RORNET_MAX_PAYLOAD_LENGTH)
        if cut_message != message:
            logger.warning('[CHAT] Cut a message that is too long')

        await self.send(
            MessageType.CHAT,
            cut_message.encode(),
            stream_id=self.chat_sid
        )

    async def send_private_chat(self, uid: int, message: str) -> None:
        """Sends a private message to a user.

        :param uid: The uid of the user to send the message to.
        :param message: The message to send. It's cut after the last
        whole character that fits in 8000 bytes.
        """
        logger.info('[PRIV] to_uid=%d message=%r', uid, message)

        await self.send(
            MessageType.PRIVATE_CHAT,
            pack_text_struct('<I8000s', uid, message),
            stream_id=self.chat_sid
        )

    async def send_game_cmd(self, command: str) -> None:
        """Sends a game command (Angelscript) to the server.

        :param command: The command to send.
        """
        logger.debug('[GCMD] [SEND] game_cmd=%r', command)

        await self.send(MessageType.GAME_CMD, command.encode(), stream_id=0)

    async def move_bot(self, position: Vector3) -> None:
        """Moves the bot to a new position.

        :param position: The position to move the bot to, in meters.
        :raises ValueError: If a coordinate isn't a finite 32-bit float.
        """
        await self.character.move(position)

    async def rotate_bot(self, rotation: float) -> None:
        """Rotates the bot in place.

        :param rotation: The new rotation of the bot, in radians.
        :raises ValueError: If the rotation isn't a finite 32-bit float.
        """
        await self.character.rotate(rotation)


_PACKET_HANDLERS = get_packet_handlers(RoRConnection)
