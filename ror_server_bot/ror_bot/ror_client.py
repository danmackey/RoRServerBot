import asyncio
import logging
import math
from enum import auto, StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self

from ror_server_bot import __version__
from ror_server_bot.config import Announcements, RoRClientConfig

from .chat import cut_text, split_chat_message
from .commands import (
    command,
    CommandContext,
    CommandError,
    CommandRegistry,
    InvalidArgumentsError,
)
from .dispatcher import CommandDispatcher
from .enums import AuthStatus, Color, StreamType
from .events import ChatEvent, FrameStepEvent, UserLeaveEvent
from .models import Vector3
from .ror_connection import RoRConnection
from .stream_recorder import PlaybackSession, StreamRecorder
from .user import StreamNotFoundError

logger = logging.getLogger(__name__)

COUNTDOWN_MAX_SEC = 10
"""The longest countdown that a player can start. It sends a message every
second."""

COUNTDOWN_DEFAULT_SEC = 3
"""The length of a countdown that the player doesn't choose."""

COUNTDOWN2_SEC = 5
"""The length of the `countdown2` command."""

SERVER_COMMAND_MAX_BYTES = 255
"""The most text, in bytes, that the server's `!say`, `!kick` and `!ban`
commands take."""

STAFF = AuthStatus.MOD | AuthStatus.ADMIN

STATUS_MESSAGES = {
    'brb': 'will brb!',
    'afk': 'is afk',
    'back': 'is back',
    'gtg': 'is gtg',
}
"""What the bot says after the player's name, by the name of the command."""

EMERGENCY_SERVICES = {
    'police': 'law enforcement',
    'ems': 'emergency medical services',
    'fire': 'the fire department',
}
"""What the player requests, by the name of the command."""

ROLEPLAY_MAX_CHARS = 80
"""The longest location or name that the bot repeats. A single word of this
length still fits one chat message, together with its color codes."""

SERVER_COMMANDS = (
    'rules',
    'motd',
    'vehiclelimit',
    'boost',
    'boost2',
    'boost3',
    'boost4',
)
"""Commands of the server or its scripts, which players call with `!`. The
bot points out the right prefix to players who use its own."""


def _join_roleplay_text(args: list[str]) -> str:
    """Join the words of a location or name.

    :raises CommandError: If the text is too long to repeat.
    """
    text = ' '.join(args)
    if len(text) > ROLEPLAY_MAX_CHARS:
        raise CommandError(
            f'Please use at most {ROLEPLAY_MAX_CHARS} characters'
        )
    return text


class RecordingCommand(StrEnum):
    """Enum of subcommands for stream recording commands."""
    START = auto()
    STOP = auto()
    PAUSE = auto()
    RESUME = auto()
    PLAY = auto()


def _is_id(arg: str) -> bool:
    """Check if an argument is a user id or a stream id, and not a name."""
    return arg.isascii() and arg.isdigit()


def _join_stream_ids(playbacks: list[PlaybackSession]) -> str:
    return ', '.join(str(playback.stream_id) for playback in playbacks)


class AnnouncementsHandler:
    """Picks the next announcement each time the delay is over."""

    def __init__(self, announcements: Announcements) -> None:
        """Create a new AnnouncementsHandler.

        :param announcements: The announcements to make.
        """
        self._announcements = announcements
        self._time: float = 0
        self._idx: int = 0

    def try_next(self, delta: float) -> str | None:
        """Try to get the next announcement. Returns None if disabled or
        no announcement is ready. Otherwise, returns the announcement.

        The announcement format is as follows:
        ```
        <color>ANNOUNCEMENT: <message>
        ```
        Where `<color>` is the hex color to use for the announcement and
        `<message>` is the message to announce.

        :param delta: The time since the last frame step.
        :return: The announcement if one is ready, otherwise None.
        """
        if not self._announcements.enabled:
            return None

        self._time += delta

        if self._time < self._announcements.delay:
            return None

        self._time = 0

        messages = self._announcements.messages
        message = messages[self._idx]
        self._idx = (self._idx + 1) % len(messages)

        return f'{self._announcements.color}ANNOUNCEMENT: {message}'


class RoRClient:
    """The bot on one server: the chat commands, the announcements and the
    stream recorder."""

    def __init__(
        self,
        client_config: RoRClientConfig,
        recordings_folder: Path
    ) -> None:
        """Create a new RoRClient.

        :param client_config: The configuration to use for the client.
        :param recordings_folder: The folder of the recordings.
        """
        self.id = client_config.id
        """The id of the client in the config."""

        self.server = RoRConnection(
            username=client_config.user.name,
            user_token=client_config.user.token.get_secret_value(),
            password=client_config.server.password.get_secret_value(),
            host=client_config.server.host,
            port=client_config.server.port,
            language=client_config.user.language,
            spawn_position=Vector3(*client_config.spawn_position),
            spawn_rotation=math.radians(client_config.spawn_rotation),
        )

        self.stream_recorder = StreamRecorder(self.server, recordings_folder)

        self._announcements_handler = AnnouncementsHandler(
            client_config.announcements
        )

        self._command_prefix = client_config.command_prefix
        self._dispatcher = CommandDispatcher(
            self,
            COMMANDS,
            self._command_prefix
        )

        self._countdown_task: asyncio.Task | None = None
        """The task of the command that is counting down, if any."""

        self._fps = 0
        """The frame steps per second, measured over the last second."""
        self._frame_count = 0
        self._frame_time: float = 0

        self.server.on(FrameStepEvent, self._on_frame_step)
        self.server.on(ChatEvent, self._on_chat)
        self.server.on(UserLeaveEvent, self._on_user_leave)

    @property
    def auth_status(self) -> AuthStatus:
        """The authentication status of the client."""
        return self.server.auth_status

    async def __aenter__(self) -> Self:
        """Connect to the server. This makes one attempt. The client can
        connect again after it disconnects.

        :return: The connected client.
        :raises OSError: If the attempt fails.
        """
        await self.server.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            await self.server.__aexit__(exc_type, exc_val, exc_tb)
        finally:
            # The server gives the same user and stream ids to other players
            # after a reconnect.
            self._dispatcher.forget_all_users()
            await self.stream_recorder.end_session()

    async def _on_frame_step(self, event: FrameStepEvent) -> None:
        self._frame_count += 1
        self._frame_time += event.delta
        if self._frame_time >= 1:
            self._fps = round(self._frame_count / self._frame_time)
            self._frame_count = 0
            self._frame_time = 0

        message = self._announcements_handler.try_next(event.delta)

        if message is not None:
            await self.send_chat_lines(message)

    async def _on_chat(self, event: ChatEvent) -> None:
        await self._dispatcher.dispatch(event.uid, event.message)

    def _on_user_leave(self, event: UserLeaveEvent) -> None:
        self._dispatcher.forget_user(event.uid)

    @command(
        'help',
        usage='[command]',
        description='Lists the commands, or shows help for a command.',
        max_args=1,
    )
    async def _help(self, ctx: CommandContext) -> None:
        await ctx.reply(self._dispatcher.get_help(ctx.user, *ctx.args))

    @command('prefix', description='Retrieves the command prefix.')
    async def _prefix(self, ctx: CommandContext) -> None:
        await ctx.reply(
            f'The prefix for commands is: {self._command_prefix}'
        )

    @command('ping', description='Pings the bot.')
    async def _ping(self, ctx: CommandContext) -> None:
        await ctx.reply('pong')

    @command('pong', description='Confuses the bot.')
    async def _pong(self, ctx: CommandContext) -> None:
        await ctx.reply(
            "... what are you doing? That's my text! You're supposed to say "
            f'{self._command_prefix}ping, so I can say pong. Not the other '
            'way around!!!'
        )

    @command('fps', description='Shows the frame rate of the bot.')
    async def _show_fps(self, ctx: CommandContext) -> None:
        await ctx.reply(f'Current FPS of the bot: {self._fps}')

    @command(
        'brb',
        aliases=('afk', 'back', 'gtg'),
        description='Tells everyone your status.',
    )
    async def _status(self, ctx: CommandContext) -> None:
        username = ctx.user.username_colored
        await ctx.reply(f'{username} {STATUS_MESSAGES[ctx.name]}')

    @command(
        'police',
        aliases=('ems', 'fire'),
        usage='<location>',
        description='Requests an emergency service at a location.',
        min_args=1,
        max_args=None,
    )
    async def _emergency(self, ctx: CommandContext) -> None:
        location = _join_roleplay_text(ctx.args)
        username = ctx.user.username_colored
        await ctx.reply(
            f'{username} is requesting {EMERGENCY_SERVICES[ctx.name]} at '
            f'{location}'
        )

    @command(
        'rip',
        usage='<name>',
        description='Pays tribute to someone.',
        min_args=1,
        max_args=None,
    )
    async def _rip(self, ctx: CommandContext) -> None:
        name = _join_roleplay_text(ctx.args)
        await ctx.reply(
            f'RiP {Color.CYAN}{name}{Color.WHITE} you have been our greatest '
            'source of inspiration and courage!'
        )

    @command('kickme', description='Kicks you from the server.')
    async def _kickme(self, ctx: CommandContext) -> None:
        if not self.auth_status.has_any(STAFF):
            raise CommandError(
                "I can't kick you, because I'm not a moderator or admin here"
            )

        await self.kick(
            ctx.user.unique_id,
            'He asked for it... literally!'
        )

    @command(
        SERVER_COMMANDS[0],
        aliases=SERVER_COMMANDS[1:],
        description='Points out the prefix of the server commands.',
        max_args=None,
        hidden=True,
    )
    async def _wrong_prefix(self, ctx: CommandContext) -> None:
        raise CommandError(f'Wrong prefix. Correct form is: !{ctx.name}')

    @command('version', description='Shows the version of the bot.')
    async def _version(self, ctx: CommandContext) -> None:
        await ctx.reply(f'RoR Server Bot v{__version__}')

    @command(
        'countdown',
        usage=f'[1-{COUNTDOWN_MAX_SEC}]',
        description=(
            f'Starts a countdown of 1 to {COUNTDOWN_MAX_SEC} seconds, or '
            f'{COUNTDOWN_DEFAULT_SEC} if you leave out the number.'
        ),
        max_args=1,
    )
    async def _countdown(self, ctx: CommandContext) -> None:
        seconds = int(ctx.args[0]) if ctx.args else COUNTDOWN_DEFAULT_SEC

        if not 1 <= seconds <= COUNTDOWN_MAX_SEC:
            raise CommandError(
                f'The countdown must be 1 to {COUNTDOWN_MAX_SEC} seconds'
            )

        await self._run_countdown(ctx, seconds)

    @command(
        'countdown2',
        description=f'Starts a countdown of {COUNTDOWN2_SEC} seconds.',
    )
    async def _countdown2(self, ctx: CommandContext) -> None:
        await self._run_countdown(ctx, COUNTDOWN2_SEC)

    async def _run_countdown(self, ctx: CommandContext, seconds: int) -> None:
        """Count down in chat, and return after the last message.

        This runs in the task of the command, which the connection cancels
        when it closes.

        :param ctx: The call that starts the countdown.
        :param seconds: The length of the countdown.
        :raises CommandError: If a countdown is already running.
        """
        if self._countdown_task is not None:
            raise CommandError('A countdown is already running')

        self._countdown_task = asyncio.current_task()
        try:
            # The color code in front keeps the server from running a name
            # such as `!kick 5 x` as a command. See docs/protocol.md.
            username = ctx.user.username_colored
            await ctx.reply(
                f'{username} started a {seconds} second countdown!'
            )

            for remaining in range(seconds, 0, -1):
                await ctx.reply(f'{Color.RED}\t{remaining}')
                await asyncio.sleep(1)

            await ctx.reply(f'{Color.GREEN}\tGO!!!')
        finally:
            # After a cancellation, it can already be the next countdown's.
            if self._countdown_task is asyncio.current_task():
                self._countdown_task = None

    @command(
        'cancelcountdown',
        description='Cancels the running countdown.',
        requires=STAFF,
    )
    async def _cancelcountdown(self, ctx: CommandContext) -> None:
        if self._countdown_task is None:
            raise CommandError('No countdown is running')

        self._countdown_task.cancel()
        self._countdown_task = None
        await ctx.reply('Countdown canceled')

    @command(
        'movebot',
        usage='<x> <y> <z>',
        description='Moves the bot to a different position on the map.',
        requires=STAFF,
        min_args=3,
        max_args=3,
    )
    async def _movebot(self, ctx: CommandContext) -> None:
        x, y, z = map(float, ctx.args)
        new_pos = Vector3(x=x, y=y, z=z)

        await self.move_bot(new_pos)
        await ctx.reply(f'Moved bot to {new_pos}')

    @command(
        'rotatebot',
        usage='<rotation>',
        description='Rotates the bot a number of degrees.',
        requires=STAFF,
        min_args=1,
        max_args=1,
    )
    async def _rotatebot(self, ctx: CommandContext) -> None:
        rotation_degrees = float(ctx.args[0])

        await self.rotate_bot(math.radians(rotation_degrees))
        await ctx.reply(f'Rotated bot to {rotation_degrees}')

    @command(
        'getpos',
        usage='[sid]',
        description=(
            'Gets your current position on the map, or the position of one '
            'of your streams.'
        ),
        max_args=1,
    )
    async def _getpos(self, ctx: CommandContext) -> None:
        if ctx.args:
            await self._reply_stream_position(ctx, int(ctx.args[0]))
            return

        try:
            position = self.server.users.get_current_stream(ctx.user).position
        except StreamNotFoundError:
            position = None

        if position is None:
            raise CommandError('Could not get your position')

        await ctx.reply(f'Your position is: {position:.2f}')

    async def _reply_stream_position(
        self,
        ctx: CommandContext,
        sid: int
    ) -> None:
        try:
            position = ctx.user.get_position(sid)
        except StreamNotFoundError as exc:
            raise CommandError('You have no stream with that ID') from exc

        if position is None:
            raise CommandError('Could not get the position of that stream')

        await ctx.reply(f'The position of stream {sid} is: {position:.2f}')

    @command(
        'getrot',
        description='Gets your current rotation on the map.',
    )
    async def _getrot(self, ctx: CommandContext) -> None:
        try:
            stream = self.server.users.get_current_stream(ctx.user)
        except StreamNotFoundError as exc:
            raise CommandError('Could not get your rotation') from exc

        if stream.register.type is StreamType.ACTOR:
            raise CommandError('Your rotation is only available on foot')
        if stream.rotation is None:
            raise CommandError('Could not get your rotation')

        rotation_degrees = math.degrees(stream.rotation)
        await ctx.reply(f'Your rotation is: {rotation_degrees:.2f}')

    @command(
        'record',
        usage='<start|stop|pause|resume> [sid] [uid] [filename]',
        description=(
            'Manages stream recordings. If a stream ID is not provided, the '
            'current stream will be used. The user ID is for a stream of '
            'another user. The filename is only for start, and must not be '
            'a number.'
        ),
        requires=STAFF,
        min_args=1,
        max_args=4,
    )
    async def _record(self, ctx: CommandContext) -> None:
        subcommand = RecordingCommand(ctx.args[0])
        if subcommand is RecordingCommand.PLAY:
            raise InvalidArgumentsError()

        ids = ctx.args[1:]
        filename = None
        if (
            subcommand is RecordingCommand.START
            and ids
            and not _is_id(ids[-1])
        ):
            filename = ids.pop()
        if len(ids) > 2:
            raise InvalidArgumentsError()

        if ids:
            sid = int(ids[0])
            uid = int(ids[1]) if len(ids) > 1 else ctx.user.unique_id
        elif ctx.user.current_stream is not None:
            # The vehicle can belong to another user.
            uid = ctx.user.current_stream.unique_id
            sid = ctx.user.current_stream.stream_id
        else:
            raise CommandError('Could not find your current stream')

        match subcommand:
            case RecordingCommand.START:
                self.stream_recorder.start_recording(uid, sid, filename)
                await ctx.reply(f'Started recording uid={uid} sid={sid}')
            case RecordingCommand.STOP:
                saved = await self.stream_recorder.stop_recording(uid, sid)
                await ctx.reply(
                    f'Stopped recording uid={uid} sid={sid}, saved as {saved}'
                )
            case RecordingCommand.PAUSE:
                self.stream_recorder.pause_recording(uid, sid)
                await ctx.reply(f'Paused recording uid={uid} sid={sid}')
            case RecordingCommand.RESUME:
                self.stream_recorder.resume_recording(uid, sid)
                await ctx.reply(f'Resumed recording uid={uid} sid={sid}')

    @command(
        'playback',
        usage=(
            '<play [filename] [loop]|stop [sid]|pause [sid]|resume [sid]>'
        ),
        description=(
            'Controls playback of recordings. Without a filename, the latest '
            'recording plays. It plays once, or repeats with loop. Without a '
            'stream ID, the others apply to every playback.'
        ),
        requires=STAFF,
        min_args=1,
        max_args=3,
    )
    async def _playback(self, ctx: CommandContext) -> None:
        subcommand = RecordingCommand(ctx.args[0])
        args = ctx.args[1:]

        if subcommand is RecordingCommand.PLAY:
            loop = args[-1:] == ['loop']
            if loop:
                args.pop()
            if len(args) > 1:
                raise InvalidArgumentsError()
            await self._play(ctx, args[0] if args else None, loop)
            return

        if len(args) > 1:
            raise InvalidArgumentsError()
        sid = int(args[0]) if args else None

        match subcommand:
            case RecordingCommand.STOP:
                playbacks = await self.stream_recorder.stop_playback(sid)
                await ctx.reply(
                    f'Stopped playback sid={_join_stream_ids(playbacks)}'
                )
            case RecordingCommand.PAUSE:
                playbacks = self.stream_recorder.pause_playback(sid)
                await ctx.reply(
                    f'Paused playback sid={_join_stream_ids(playbacks)}'
                )
            case RecordingCommand.RESUME:
                playbacks = self.stream_recorder.resume_playback(sid)
                await ctx.reply(
                    f'Resumed playback sid={_join_stream_ids(playbacks)}'
                )
            case _:
                raise InvalidArgumentsError()

    async def _play(
        self,
        ctx: CommandContext,
        filename: str | None,
        loop: bool
    ) -> None:
        playback = await self.stream_recorder.play_recording(
            filename,
            loop=loop
        )
        await ctx.reply(
            f'Started playback sid={playback.stream_id} of '
            f'{playback.recording.filename}{' in a loop' if loop else ''}'
        )

    @command(
        'recordings',
        description='Lists available recordings.',
        requires=STAFF,
    )
    async def _recordings(self, ctx: CommandContext) -> None:
        recordings = self.stream_recorder.available_recordings
        if recordings:
            files = '\n'.join(file.name for file in recordings)
            await ctx.reply(f'Available recordings:\n{files}')
        else:
            await ctx.reply('No recordings available')

    async def send_chat(self, message: str) -> None:
        """Send one chat message to the server, without splitting it.

        :param message: The message to send.
        """
        await self.server.send_chat(message)

    async def send_chat_lines(self, text: str) -> None:
        """Send a text of any length to the chat. Each line is a message of
        its own, and long lines are split.

        :param text: The text to send. It must not start with text from a
        player.
        """
        for message in split_chat_message(text):
            await self.send_chat(message)

    async def send_error_reply(self, uid: int, message: str) -> None:
        """Tell a player why a command failed. Only that player sees it if
        the bot is a moderator or admin, and otherwise everyone does.

        It's always one message, so that a long line that the error repeats
        can't fill the chat.

        :param uid: The uid of the player.
        :param message: The message to send. It must not start with text
        from a player. It's cut after the last whole character that fits
        in `SERVER_COMMAND_MAX_BYTES`.
        """
        # `send_private_chat` doesn't work. See docs/protocol.md.
        if self.auth_status.has_any(STAFF):
            await self.say(uid, message)
        else:
            await self.send_chat(cut_text(message, SERVER_COMMAND_MAX_BYTES))

    async def send_private_chat(self, uid: int, message: str) -> None:
        """Send a private chat message to a user.

        :param uid: The user's UID.
        :param message: The message to send.
        """
        await self.server.send_private_chat(uid, message)

    async def kick(self, uid: int, reason: str = 'No reason given') -> None:
        """Kicks a user from the server.

        :param uid: The uid of the user to kick.
        :param reason: The reason for kicking the user, defaults to
        'No reason given'. It's cut after the last whole character that
        fits in `SERVER_COMMAND_MAX_BYTES`.
        """
        await self._send_server_command('kick', uid, reason)

    async def ban(self, uid: int, reason: str = 'No reason given') -> None:
        """Bans a user from the server.

        :param uid: The uid of the user to ban.
        :param reason: The reason for banning the user, defaults to
        'No reason given'. It's cut after the last whole character that
        fits in `SERVER_COMMAND_MAX_BYTES`.
        """
        await self._send_server_command('ban', uid, reason)

    async def say(self, uid: int, message: str) -> None:
        """Send a message as a user anonymously.

        :param uid: The uid of the user to send the message to. If -1,
        the message will be sent to everyone.
        :param message: The message to send. It's cut after the last whole
        character that fits in `SERVER_COMMAND_MAX_BYTES`.
        """
        await self._send_server_command('say', uid, message)

    async def _send_server_command(
        self,
        command: str,
        uid: int,
        text: str
    ) -> None:
        """Run a command of the server that takes a user and a text.

        :param command: The name of the command, without the `!`.
        :param uid: The uid of the user.
        :param text: The text. It's cut after the last whole character that
        fits in `SERVER_COMMAND_MAX_BYTES`.
        """
        text = cut_text(text, SERVER_COMMAND_MAX_BYTES)
        await self.send_chat(f'!{command} {uid} {text}')

    async def send_game_cmd(self, cmd: str) -> None:
        """Send a game command to the server.

        :param cmd: The command to send.
        """
        await self.server.send_game_cmd(cmd)

    async def move_bot(self, position: Vector3) -> None:
        """Move the bot to a position.

        :param position: The position to move the bot to, in meters.
        """
        await self.server.move_bot(position)

    async def rotate_bot(self, rotation: float) -> None:
        """Rotate the bot to a rotation.

        :param rotation: The new rotation of the bot, in radians.
        """
        await self.server.rotate_bot(rotation)


COMMANDS = CommandRegistry(RoRClient)
"""Built on import, so that a duplicate name fails it."""
