import asyncio
import contextvars
import json
import logging
import ntpath
import re
import struct
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from enum import auto, Enum
from pathlib import Path
from typing import Self

from pathvalidate import sanitize_filename
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ror_server_bot import RORNET_VERSION

from .chat import split_chat_message
from .commands import CommandError
from .events import (
    FrameStepEvent,
    ListenerResult,
    StreamDataEvent,
    StreamUnregisterEvent,
    UserLeaveEvent,
)
from .models import ActorStreamData, ActorStreamRegister, UserInfo
from .ror_connection import RoRConnection
from .user import StreamNotFoundError
from .user_registry import UserNotFoundError

RECORDING_FORMAT_VERSION = '0.2.0'
"""The version of the files that the bot saves."""

READABLE_VERSIONS = ('0.1.0', RECORDING_FORMAT_VERSION)
"""The format versions that can be loaded. 0.2.0 renamed two fields of
`ActorStreamData`, which recordings only store as packed bytes, so files in
the 0.1.0 format have the same layout.

In both versions, the stream of an older file can also have a position, a
rotation and an actor type. Nothing needs them, so they're ignored."""

MAX_RECORDING_FRAMES = 18_000
"""The most frames in a recording. The game sends at most 10 a second, so
this is at least 30 minutes."""

RECORDING_EXTENSION = '.rec'

RECORDING_PATTERN = f'*{RECORDING_EXTENSION}'
"""Matches the filename of a recording. Case only matters where it does for
the file system."""

MAX_FILENAME_BYTES = 255
"""The longest filename that Linux file systems allow, in UTF-8."""

logger = logging.getLogger(__name__)

_file_worker = ThreadPoolExecutor(1, 'recorder')
"""Saves and loads the recordings of all clients, which share a folder. One
thread keeps them in order: nothing loads a file that is still being written,
and `StreamRecorder.last_recording` is the last one to stop."""


class StreamRecordingError(CommandError):
    """Raised when there is an error with the stream recording."""


class InvalidFilenameError(StreamRecordingError):
    """Raised when the filename of a recording isn't a safe, bare name."""

    def __init__(self) -> None:
        super().__init__('That is not a valid filename')


class FilenameTakenError(StreamRecordingError):
    """Raised when a new recording would replace another one."""

    def __init__(self) -> None:
        super().__init__('There already is a recording with that name')


class RecordingNotFoundError(StreamRecordingError):
    """Raised when there is no recording to load."""

    def __init__(self, message: str = 'Could not find that recording') -> None:
        super().__init__(message)


class UnreadableRecordingError(StreamRecordingError):
    """Raised when a file is corrupt, or isn't a recording."""

    def __init__(self) -> None:
        super().__init__('That file is unreadable, or not a recording')


class EmptyRecordingError(StreamRecordingError):
    """Raised when a recording has no frames to play."""

    def __init__(self) -> None:
        super().__init__('That recording is empty')


class RecordingVersionError(StreamRecordingError):
    """Raised when a recording has a format version that can't be loaded."""

    def __init__(self, version: str) -> None:
        super().__init__(
            f'That recording has format version {version}, but the current '
            f'one is {RECORDING_FORMAT_VERSION}'
        )


class RecordingProtocolError(StreamRecordingError):
    """Raised when a recording is from another RoRnet version."""

    def __init__(self, protocol: str) -> None:
        super().__init__(
            f'That recording is from {protocol}, but the current version is '
            f'{RORNET_VERSION}'
        )


def resolve_recording(folder: Path, filename: str) -> Path:
    """Find the path of a recording. The filename can come from chat, so
    only a bare name that is safe on every platform is accepted.

    :param folder: The recordings folder.
    :param filename: The filename of the recording. The extension is added
    if it's missing.
    :return: The path of the recording, which might not exist.
    """
    if (
        not filename.isprintable()
        or sanitize_filename(filename, platform='universal') != filename
        # pathvalidate misses some reserved names, such as CONIN$.
        or ntpath.isreserved(filename)
        # The checks above accept these.
        or filename in ('', '.', '..')
    ):
        raise InvalidFilenameError()

    if not Path(filename).match(RECORDING_PATTERN):
        filename += RECORDING_EXTENSION
    if len(filename.encode()) > MAX_FILENAME_BYTES:
        raise InvalidFilenameError()

    # A symlink can lead out of the folder.
    path = (folder / filename).resolve()
    if path.parent != folder.resolve():
        raise InvalidFilenameError()

    return path


class RecordingStatus(Enum):
    """The status of a recording."""

    STOPPED = auto()
    """The recording hasn't started, or it has ended."""
    RECORDING = auto()
    PAUSED = auto()


class PlaybackStatus(Enum):
    """The status of a playback."""

    STOPPED = auto()
    """The playback hasn't started, or it has ended."""
    PLAYING = auto()
    PAUSED = auto()


class Recording(BaseModel):
    """The frames of one stream, and what is needed to play them back."""

    # `hide_input_in_errors` has to be set here too, because the setting on
    # `UserInfo` doesn't apply when it is validated as part of a recording.
    model_config = ConfigDict(hide_input_in_errors=True)

    user: UserInfo
    stream: ActorStreamRegister
    frames: list[ActorStreamData] = Field(default_factory=list, repr=False)
    filename: Path = Field(default_factory=Path)
    format_version: str = RECORDING_FORMAT_VERSION
    """The version of the file that the recording was loaded from. Saving
    always writes the current one."""

    @model_validator(mode='after')
    def _default_filename(self) -> Self:
        if self.filename == Path():
            self.reset_filename()
        return self

    def reset_filename(self) -> None:
        """Change the filename to one with the ids and the current time."""
        time = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        uid = self.user.unique_id
        sid = self.stream.origin_stream_id
        self.filename = Path(
            f'{uid:04d}-{sid:02d}-{time}{RECORDING_EXTENSION}'
        )

    @classmethod
    def load(cls, folder: Path, filename: str) -> Self:
        """Load a recording from a file.

        :param folder: The recordings folder.
        :param filename: The filename of the recording to load.
        :return: The loaded recording.
        :raises StreamRecordingError: With the reason, if it can't be loaded.
        """
        recording_path = resolve_recording(folder, filename)

        logger.info('[REC] Loading recording %s', filename)

        try:
            contents = recording_path.read_bytes()
        except FileNotFoundError as exc:
            raise RecordingNotFoundError() from exc
        except OSError as exc:
            logger.warning('[REC] Could not open recording: %s', exc)
            raise UnreadableRecordingError() from exc

        try:
            return cls._parse(contents, recording_path.name)
        except (
            KeyError,
            RecursionError,
            struct.error,
            TypeError,
            ValueError,
        ) as exc:
            reason = type(exc).__name__

        # The original error can hold the contents of the file, which can
        # include a token and a password in older recordings. Raising outside
        # of the `except` block leaves that error out of the new one.
        logger.warning('[REC] Unreadable recording %s: %s', filename, reason)
        raise UnreadableRecordingError()

    @classmethod
    def _parse(cls, contents: bytes, filename: str) -> Self:
        """Create a recording from the contents of its file.

        :param contents: The contents of the file.
        :param filename: The filename of the recording. The stored one could
        lead out of the recordings folder.
        :return: The recording.
        :raises StreamRecordingError: If its versions aren't supported, or it
        has no frames.
        """
        data = json.loads(contents.decode())

        # The errors show the versions, so those can't be just anything.
        version = data['version']
        if not re.fullmatch(r'[0-9]{1,4}(\.[0-9]{1,4}){1,3}', version):
            raise ValueError('Invalid format version')
        if version not in READABLE_VERSIONS:
            raise RecordingVersionError(version)

        protocol = data['protocol']
        if not re.fullmatch(r'RoRnet_[0-9]{1,4}\.[0-9]{1,4}', protocol):
            raise ValueError('Invalid protocol')
        # The game defines `node_data`, which the bot only passes on, so the
        # format version says nothing about its encoding.
        if protocol != RORNET_VERSION:
            raise RecordingProtocolError(protocol)

        recording = data['recording']
        # Older versions of the bot could save a recording without frames.
        if recording['frames'] == []:
            raise EmptyRecordingError()

        recording['frames'] = [
            ActorStreamData.from_bytes(bytes.fromhex(frame))
            for frame in recording['frames']
        ]
        recording['filename'] = filename
        recording['format_version'] = version

        loaded = cls(**recording)
        if not loaded.frames:
            raise ValueError('Invalid frames')
        # Fails if a number doesn't fit, which would only show in the playback.
        loaded.stream.pack()
        return loaded

    def save(self, folder: Path) -> None:
        """Save the recording to a file, without the user's token and
        password.

        :param folder: The recordings folder, which has to exist.
        :raises FilenameTakenError: If the file already exists.
        """
        if not self.frames:
            raise StreamRecordingError('Nothing was recorded')

        logger.info('[REC] Saving recording %s', self.filename)

        recording = self.model_dump(
            mode='json',
            exclude={'frames', 'format_version'}
        )
        # Playback doesn't need these, but loading expects the fields.
        recording['user'] |= {'user_token': '', 'server_password': ''}
        recording['frames'] = [frame.pack().hex() for frame in self.frames]

        data = {
            'version': RECORDING_FORMAT_VERSION,
            'protocol': RORNET_VERSION,
            'recording': recording
        }

        path = folder / self.filename
        try:
            with open(path, 'xb') as file:
                # `json.dumps` would hold the interpreter lock for the whole
                # recording, and block the event loop even from a thread.
                for chunk in json.JSONEncoder().iterencode(data):
                    file.write(chunk.encode())
        except FileExistsError as exc:
            raise FilenameTakenError() from exc
        except OSError:
            # An incomplete file would keep the filename.
            path.unlink(missing_ok=True)
            raise


class RecordingSession:
    """Captures the frames of one stream of a user while they arrive."""

    def __init__(
        self,
        server: RoRConnection,
        recording: Recording,
        on_full: Callable[[], ListenerResult]
    ) -> None:
        """Create a session. It captures nothing until it's started.

        :param server: The connection that receives the stream.
        :param recording: The recording to add the frames to.
        :param on_full: Called when the recording has `MAX_RECORDING_FRAMES`
        frames. It has to stop the session.
        """
        self.server = server
        self.recording = recording
        self._on_full = on_full
        self._status = RecordingStatus.STOPPED

    @property
    def is_recording(self) -> bool:
        return self._status is RecordingStatus.RECORDING

    def _on_stream_data(self, event: StreamDataEvent) -> ListenerResult:
        """Record a frame if it is from the stream of this session.

        :param event: The stream data, and the user and stream it is from.
        :return: What `on_full` returns, if this was the last frame.
        """
        if event.uid != self.recording.user.unique_id:
            return None  # not our user

        register = event.stream.register
        if not (
            isinstance(register, ActorStreamRegister)
            and isinstance(event.data, ActorStreamData)
        ):
            return None

        if register.origin_stream_id != self.recording.stream.origin_stream_id:
            return None

        if not self.is_recording:
            return None

        self.recording.frames.append(event.data)
        if len(self.recording.frames) < MAX_RECORDING_FRAMES:
            return None
        return self._on_full()

    def start(self) -> None:
        """Start recording. This will attach a listener to the RoRConnection
        to record the stream data.
        """
        logger.info('[REC] Starting recording %s', self.recording.filename)
        self._status = RecordingStatus.RECORDING
        self.server.on(StreamDataEvent, self._on_stream_data)

    def pause(self) -> None:
        """Pause recording."""
        logger.info('[REC] Pausing recording %s', self.recording.filename)
        self._status = RecordingStatus.PAUSED

    def resume(self) -> None:
        """Unpause recording."""
        logger.info('[REC] Resuming recording %s', self.recording.filename)
        self._status = RecordingStatus.RECORDING

    def stop(self) -> None:
        """Stop recording. This will remove the listener from the RoRConnection
        that was recording the stream data.
        """
        logger.info('[REC] Stopping recording %s', self.recording.filename)
        self._status = RecordingStatus.STOPPED

        logger.debug(
            '[REC] Data frames=%d %s',
            len(self.recording.frames),
            self.recording
        )

        self.server.remove_listener(StreamDataEvent, self._on_stream_data)


class PlaybackSession:
    """Plays a recording as a stream of the bot."""

    def __init__(
        self,
        server: RoRConnection,
        recording: Recording,
        on_end: Callable[['PlaybackSession'], Awaitable[None]] | None = None
    ) -> None:
        """Create a session. It sends nothing until it's played.

        :param server: The connection to play the recording on.
        :param recording: The recording to play. It isn't changed.
        :param on_end: Called on the first step after the last frame. It has
        to stop the session. Without it, the recording repeats.
        """
        self.server = server
        self.recording = recording
        self._on_end = on_end
        self._status = PlaybackStatus.STOPPED
        self._stream_id: int | None = None
        self._time_delta = 0.0
        self._last_frame_idx = 0
        self._curr_frame_idx = 0
        self._is_sending = False

    @property
    def status(self) -> PlaybackStatus:
        return self._status

    @property
    def stream_id(self) -> int | None:
        """The stream id of the playback, once it's registered."""
        return self._stream_id

    @property
    def curr_frame(self) -> ActorStreamData:
        """The frame to send next."""
        return self.recording.frames[self._curr_frame_idx]

    @property
    def last_frame(self) -> ActorStreamData:
        """The frame that the current one is timed against."""
        return self.recording.frames[self._last_frame_idx]

    async def _on_frame_step(self, event: FrameStepEvent) -> None:
        """Send the next frame if it is due. Each step runs as a task of its
        own, so a step can come while an earlier one is still sending.

        A step sends one frame at most. Frames sent together would have the
        same time, and the game divides by the time between two frames."""
        if self._status is PlaybackStatus.PLAYING:
            self._time_delta += event.delta

            if self._is_sending:
                return

            if (
                self._on_end is not None
                and self._curr_frame_idx >= len(self.recording.frames)
            ):
                await self._on_end(self)
                return

            # The time comes from the player, so it can go backwards.
            exp_delta = max(
                0,
                self.curr_frame.time - self.last_frame.time
            ) / 1000

            if self._time_delta >= exp_delta:
                if self._curr_frame_idx == self._last_frame_idx:
                    # The first frame starts the clock.
                    self._time_delta = 0
                else:
                    # A late frame shortens the wait for the next one.
                    self._time_delta -= exp_delta

                if self._stream_id is None:
                    raise StreamRecordingError('That playback has no stream')

                # Sending replaces the time, which the next loop still needs.
                frame = self.curr_frame.model_copy()

                # advance 1 frame in index
                self._last_frame_idx = self._curr_frame_idx
                self._curr_frame_idx += 1
                frame_count = len(self.recording.frames)
                if (
                    self._on_end is None
                    and self._curr_frame_idx >= frame_count
                ):
                    # A single frame repeats on every step.
                    self._curr_frame_idx = min(1, frame_count - 1)
                    self._last_frame_idx = 0

                # stream the frame
                self._is_sending = True
                try:
                    await self.server.send_actor_stream_data(
                        self._stream_id,
                        frame,
                    )
                finally:
                    self._is_sending = False

    async def play(self) -> None:
        """Play the recording. This will stream the recording to the
        server."""
        logger.info('[REC] Playing recording %s', self.recording.filename)

        self._status = PlaybackStatus.PLAYING
        # Registering a stream gives it the ids of the bot.
        self._stream_id = await self.server.register_stream(
            self.recording.stream.model_copy()
        )
        self.server.on(FrameStepEvent, self._on_frame_step)

    def pause(self) -> None:
        """Pause playback."""
        logger.info('[REC] Pausing playback %s', self.recording.filename)
        self._status = PlaybackStatus.PAUSED

    def resume(self) -> None:
        """Resume playback."""
        logger.info('[REC] Resuming playback %s', self.recording.filename)
        self._status = PlaybackStatus.PLAYING

    async def stop(self) -> None:
        """Stop playback, and remove the stream from the server."""
        if self._stream_id is None:
            raise StreamRecordingError('That playback has no stream')

        # Sending can fail.
        self.end()
        await self.server.unregister_stream(self._stream_id)

    def end(self) -> None:
        """Stop playback without telling the server, such as after the
        connection ended."""
        logger.info('[REC] Stopping playback %s', self.recording.filename)
        self._status = PlaybackStatus.STOPPED
        self.server.remove_listener(FrameStepEvent, self._on_frame_step)


class StreamRecorder:
    def __init__(self, server: RoRConnection, folder: Path) -> None:
        """Create a recorder. It doesn't create the folder.

        :param server: The connection to record from and play on.
        :param folder: The folder of the recordings.
        """
        self._folder = folder

        try:
            last_recording = max(
                folder.glob(RECORDING_PATTERN),
                key=lambda f: f.stat().st_mtime
            ).name
        except ValueError:
            last_recording = None

        self.last_recording: str | None = last_recording

        self.server = server
        self.playlist: list[PlaybackSession] = []
        self.recordings: dict[tuple[int, int], RecordingSession] = {}
        """The active recordings, by user id and stream id."""

        self._saving: set[str] = set()
        """The casefolded filenames of the recordings that wait for the
        worker, or that it's saving."""

        server.on(UserLeaveEvent, self._on_user_leave)
        server.on(StreamUnregisterEvent, self._on_stream_unregister)

    @property
    def available_recordings(self) -> list[Path]:
        """Get a list of all available recordings."""
        return list(self._folder.glob(RECORDING_PATTERN))

    def _run_in_worker[**P, T](
        self,
        func: Callable[P, T],
        *args: P.args,
        **kwargs: P.kwargs
    ) -> asyncio.Future[T]:
        """Run a function that uses files in the worker thread, after the
        earlier ones.

        It's submitted before this returns, and runs even if the caller is
        cancelled.

        :param func: The function.
        :return: A future with the result.
        """
        # The context has the id of the client, for the log.
        context = contextvars.copy_context()
        return asyncio.shield(
            asyncio.get_running_loop().run_in_executor(
                _file_worker,
                lambda: context.run(func, *args, **kwargs)
            )
        )

    def start_recording(
        self,
        uid: int,
        stream_id: int,
        filename: str | None = None,
    ) -> None:
        """Start recording a stream of any player.

        :param uid: The user who owns the stream.
        :param stream_id: The stream to record.
        :param filename: The filename of the recording, or None for one with
        the ids and the time.
        :raises StreamRecordingError: If the stream can't be recorded, or
        already is, or if the filename isn't valid or is taken.
        """
        # The server doesn't send the bot its own stream data.
        if uid == self.server.unique_id:
            raise StreamRecordingError("I can't record my own vehicles")

        try:
            user = self.server.users[uid]
            stream = user.get_stream(stream_id).register
        except (UserNotFoundError, StreamNotFoundError) as exc:
            raise StreamRecordingError('Could not find that stream') from exc

        if not isinstance(stream, ActorStreamRegister):
            raise StreamRecordingError('I can only record vehicles')

        key = (uid, stream_id)
        # Replacing the other recording would leave its listener behind.
        if key in self.recordings:
            raise StreamRecordingError('That stream is already being recorded')

        recording = Recording(
            user=user.info,
            stream=stream,
            filename=(
                Path() if filename is None else self._claim_filename(filename)
            )
        )
        session = RecordingSession(
            self.server,
            recording,
            lambda: self._finish_recordings([key], 'limit reached')
        )
        self.recordings[key] = session
        session.start()

    def _claim_filename(self, filename: str) -> Path:
        """Check the filename of a new recording.

        :param filename: The filename, with or without the extension.
        :return: The filename with the extension.
        :raises StreamRecordingError: If it isn't valid, or a file or a
        recording that isn't saved yet has it.
        """
        path = resolve_recording(self._folder, filename)
        # On Windows, names that only differ in case are the same file.
        active = {
            str(session.recording.filename).casefold()
            for session in self.recordings.values()
        }
        # `_saving` comes first. A save that ends in between leaves a file.
        if path.name.casefold() in active | self._saving or path.exists():
            raise FilenameTakenError()
        return Path(path.name)

    def _find_recordings(
        self,
        uid: int,
        sid: int | None
    ) -> list[RecordingSession]:
        """Find the active recordings of a user's streams.

        :param uid: The user who owns the streams.
        :param sid: The stream, or None for all of the user's streams.
        :return: The recordings, at least one.
        """
        sessions = {
            stream_id: session
            for (user_id, stream_id), session in self.recordings.items()
            if user_id == uid
        }
        if not sessions:
            raise StreamRecordingError(
                f'Nothing is being recorded for user {uid}'
            )

        if sid is None:
            return list(sessions.values())

        if sid not in sessions:
            raise StreamRecordingError(
                f'Stream {sid} of user {uid} is not being recorded'
            )

        return [sessions[sid]]

    def _save(self, recording: Recording) -> str:
        """Save a recording, in the worker thread. If that fails, it's tried
        again with the default filename: another client can have taken the
        first one, or it can make the path too long for Windows.

        :param recording: The recording to save.
        :return: The filename.
        """
        filename = recording.filename.name
        try:
            recording.save(self._folder)
        except (FilenameTakenError, OSError) as exc:
            logger.warning(
                '[REC] Could not save as %s: %r',
                recording.filename,
                exc
            )
            recording.reset_filename()
            recording.save(self._folder)
        finally:
            self._saving.discard(filename.casefold())

        self.last_recording = recording.filename.name
        return self.last_recording

    async def stop_recording(self, uid: int, sid: int | None = None) -> str:
        """Stop and save a recording.

        :param uid: The user who owns the stream, or whose current stream it
        is.
        :param sid: The stream, or None for the user's current one.
        :return: The filename.
        :raises StreamRecordingError: If the stream isn't being recorded, or
        nothing was recorded.
        """
        if sid is None:
            users = self.server.users
            register = users.get_current_stream(users[uid]).register
            # The user can be in another user's vehicle.
            uid = register.origin_source_id
            sid = register.origin_stream_id

        [session] = self._find_recordings(uid, sid)

        # Saving can fail, such as when nothing was recorded.
        del self.recordings[uid, sid]
        return await self._run_in_worker(self._save, self._stop(session))

    async def end_session(self) -> None:
        """Stop every playback, and stop and save every recording, after the
        connection ended. The user and stream ids mean nothing on the next
        connection.

        This returns when all files are written, including those of
        recordings that stopped earlier."""
        for playback in self.playlist:
            playback.end()
        self.playlist.clear()

        sessions = list(self.recordings.values())
        self.recordings.clear()
        await self._stop_and_save(sessions)

    def _stop(self, session: RecordingSession) -> Recording:
        """Stop a session, and reserve the filename until it's saved.

        :param session: The session.
        :return: The recording, which has to be saved with `_save`.
        """
        session.stop()
        recording = session.recording
        # Without frames, there won't be a file.
        if recording.frames:
            self._saving.add(recording.filename.name.casefold())
        return recording

    def _stop_and_save(
        self,
        sessions: Iterable[RecordingSession]
    ) -> asyncio.Future[list[str]]:
        """Stop recordings that nobody asked to stop, and start to save them.
        Both happen before this returns.

        :param sessions: The sessions of the recordings.
        :return: A future with what happened to each recording, for the chat.
        """
        recordings = [self._stop(session) for session in sessions]
        return self._run_in_worker(
            lambda: [self._try_save(recording) for recording in recordings]
        )

    def _try_save(self, recording: Recording) -> str:
        """Save a recording, in the worker thread. An error is only logged,
        because there is no command to answer.

        :param recording: The recording to save.
        :return: What happened to the recording, for a chat message.
        """
        try:
            if not recording.frames:
                return 'nothing was recorded'
            return f'saved as {self._save(recording)}'
        except Exception:
            logger.exception(
                '[REC] Could not save recording %s',
                recording.filename
            )
            return 'but it could not be saved'

    def _finish_recordings(
        self,
        keys: list[tuple[int, int]],
        reason: str
    ) -> ListenerResult:
        """Stop and save recordings whose source is gone, or that are full.

        They stop, and the save starts, before the return and not in the
        coroutine. The stream id could be in use again by the time that it
        runs, and the end of the connection would cancel it.

        :param keys: The user and stream ids of the recordings.
        :param reason: Why they stop, for the chat message.
        :return: A coroutine that announces the results, or None if there
        are no recordings.
        """
        if not keys:
            return None
        results = self._stop_and_save(
            [self.recordings.pop(key) for key in keys]
        )
        return self._announce(keys, reason, results)

    async def _announce(
        self,
        keys: list[tuple[int, int]],
        reason: str,
        results: asyncio.Future[list[str]]
    ) -> None:
        for (uid, sid), result in zip(keys, await results, strict=True):
            message = (
                f'Stopped recording uid={uid} sid={sid} ({reason}), {result}'
            )
            # A long filename may not fit in one chat message.
            for part in split_chat_message(message):
                await self.server.send_chat(part)

    def _on_user_leave(self, event: UserLeaveEvent) -> ListenerResult:
        return self._finish_recordings(
            [key for key in self.recordings if key[0] == event.uid],
            'player left'
        )

    def _on_stream_unregister(
        self,
        event: StreamUnregisterEvent
    ) -> ListenerResult:
        key = (event.uid, event.stream_id)
        return self._finish_recordings(
            [key] if key in self.recordings else [],
            'vehicle removed'
        )

    def pause_recording(self, uid: int, stream_id: int | None = None) -> None:
        for session in self._find_recordings(uid, stream_id):
            session.pause()

    def resume_recording(self, uid: int, stream_id: int | None = None) -> None:
        for session in self._find_recordings(uid, stream_id):
            session.resume()

    def _load(self, filename: str | None) -> Recording:
        """Load a recording, in the worker thread.

        :param filename: The filename, or None for the latest recording.
        :return: The recording.
        """
        if filename is None:
            # An earlier save has to end before this is known.
            if self.last_recording is None:
                raise RecordingNotFoundError('There are no recordings to play')
            filename = self.last_recording
        return Recording.load(self._folder, filename)

    async def play_recording(
        self,
        filename: str | None,
        *,
        loop: bool = False
    ) -> PlaybackSession:
        """Play a recording as a new stream of the bot.

        :param filename: The filename of the recording, or None for the
        latest one.
        :param loop: Whether to repeat it until it's stopped. Otherwise, the
        stream is removed after the last frame.
        :return: The playback.
        :raises StreamRecordingError: With the reason, if it can't be played.
        """
        recording = await self._run_in_worker(self._load, filename)
        playback = PlaybackSession(
            self.server,
            recording,
            None if loop else self._stop_session
        )
        await playback.play()
        self.playlist.append(playback)
        return playback

    def _find_playbacks(self, stream_id: int | None) -> list[PlaybackSession]:
        """Find active playbacks.

        :param stream_id: The stream of the playback, or None for all of
        them.
        :return: The playbacks, at least one.
        """
        playbacks = [
            playback for playback in self.playlist
            if stream_id is None or playback.stream_id == stream_id
        ]
        if not playbacks:
            raise StreamRecordingError(
                'Nothing is playing' if stream_id is None
                else f'There is no playback with stream ID {stream_id}'
            )
        return playbacks

    def pause_playback(
        self,
        stream_id: int | None = None
    ) -> list[PlaybackSession]:
        """Pause one playback, or all of them.

        :param stream_id: The stream of the playback, or None for all.
        :return: The paused playbacks.
        :raises StreamRecordingError: If there is no such playback.
        """
        playbacks = self._find_playbacks(stream_id)
        for playback in playbacks:
            playback.pause()
        return playbacks

    def resume_playback(
        self,
        stream_id: int | None = None
    ) -> list[PlaybackSession]:
        """Resume one playback, or all of them.

        :param stream_id: The stream of the playback, or None for all.
        :return: The resumed playbacks.
        :raises StreamRecordingError: If there is no such playback.
        """
        playbacks = self._find_playbacks(stream_id)
        for playback in playbacks:
            playback.resume()
        return playbacks

    async def stop_playback(
        self,
        stream_id: int | None = None
    ) -> list[PlaybackSession]:
        """Stop one playback, or all of them.

        :param stream_id: The stream of the playback, or None for all.
        :return: The stopped playbacks.
        :raises StreamRecordingError: If there is no such playback.
        """
        playbacks = self._find_playbacks(stream_id)
        for playback in playbacks:
            await self._stop_session(playback)
        return playbacks

    async def _stop_session(self, playback: PlaybackSession) -> None:
        # Another stop, or the end of the connection, can come first.
        if playback in self.playlist:
            self.playlist.remove(playback)
            await playback.stop()
