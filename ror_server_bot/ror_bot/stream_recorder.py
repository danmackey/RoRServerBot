import contextlib
import json
import logging
import ntpath
from datetime import datetime
from enum import auto, Enum
from pathlib import Path
from typing import Self

from pathvalidate import sanitize_filename
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ror_server_bot import RORNET_VERSION

from .commands import CommandError
from .events import FrameStepEvent, StreamDataEvent
from .models import ActorStreamData, ActorStreamRegister, UserInfo
from .ror_connection import RoRConnection
from .user import StreamNotFoundError
from .user_registry import UserNotFoundError

__version__ = '0.2.0'

READABLE_VERSIONS = ('0.1.0', __version__)
"""The format versions that can be loaded. 0.2.0 renamed two fields of
`ActorStreamData`, which recordings only store as packed bytes, so files in
the 0.1.0 format have the same layout.

In both versions, the stream of an older file can also have a position, a
rotation and an actor type. Nothing needs them, so they're ignored."""

logger = logging.getLogger(__name__)


class StreamRecordingError(CommandError):
    """Raised when there is an error with the stream recording."""


def resolve_recording(folder: Path, filename: str) -> Path:
    """Find the path of a recording. The filename can come from chat, so
    only a bare name that is safe on every platform is accepted.

    :param folder: The recordings folder.
    :param filename: The filename of the recording.
    :return: The path of the recording, which might not exist.
    """
    if (
        not filename.isprintable()
        or sanitize_filename(filename, platform='universal') != filename
        # pathvalidate misses some reserved names, such as CONIN$.
        or ntpath.isreserved(filename)
    ):
        raise StreamRecordingError('ERROR-INVALID_FILENAME')

    # The checks above accept '', '.', '..' and symlinks.
    path = (folder / filename).resolve()
    if path.parent != folder.resolve():
        raise StreamRecordingError('ERROR-INVALID_FILENAME')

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
    format_version: str = __version__
    """The version of the file that the recording was loaded from. Saving
    always writes the current one."""

    @model_validator(mode='after')
    def _default_filename(self) -> Self:
        if self.filename == Path():
            time = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
            uid = self.user.unique_id
            sid = self.stream.origin_stream_id
            self.filename = Path(f'{uid:04d}-{sid:02d}-{time}.rec')
        return self

    @classmethod
    def load(cls, folder: Path, filename: str) -> Self:
        """Load a recording from a file.

        :param folder: The recordings folder.
        :param filename: The filename of the recording to load.
        :return: The loaded recording.
        """
        recording_path = resolve_recording(folder, filename)

        logger.info('[REC] Loading recording %s', filename)

        if not recording_path.exists():
            raise StreamRecordingError('ERROR-NO_RECORDING_FOUND')

        with open(recording_path, 'rb') as file:
            try:
                contents = file.read().decode()
            except UnicodeDecodeError:
                # The original error holds the contents of the file, which
                # can include a token and a password in older recordings.
                raise StreamRecordingError(
                    'ERROR-INVALID_RECORDING'
                ) from None

        data = json.loads(contents)

        if 'version' not in data:
            raise StreamRecordingError('ERROR-NO_VERSION_FOUND')
        elif data['version'] not in READABLE_VERSIONS:
            raise StreamRecordingError('ERROR-VERSION_MISMATCH')

        if 'protocol' not in data:
            raise StreamRecordingError('ERROR-NO_PROTOCOL_FOUND')
        elif data['protocol'] != RORNET_VERSION:
            raise StreamRecordingError('ERROR-PROTOCOL_MISMATCH')

        if 'recording' not in data:
            raise StreamRecordingError('ERROR-NO_RECORDING_FOUND')

        recording = data['recording']
        recording['frames'] = [
            ActorStreamData.from_bytes(bytes.fromhex(frame))
            for frame in recording['frames']
        ]
        # The stored filename could lead out of the recordings folder.
        recording['filename'] = recording_path.name
        recording['format_version'] = data['version']

        return cls(**recording)

    def save(self, folder: Path) -> None:
        """Save the recording to a file, without the user's token and
        password.

        :param folder: The recordings folder, which has to exist.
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
            'version': __version__,
            'protocol': RORNET_VERSION,
            'recording': recording
        }

        with open(folder / self.filename, 'wb') as file:
            file.write(json.dumps(data).encode())


class RecordingSession:
    """Captures the frames of one stream of a user while they arrive."""

    def __init__(self, server: RoRConnection, recording: Recording) -> None:
        """Create a session. It captures nothing until it's started.

        :param server: The connection that receives the stream.
        :param recording: The recording to add the frames to.
        """
        self.server = server
        self.recording = recording
        self._status = RecordingStatus.STOPPED

    @property
    def is_recording(self) -> bool:
        return self._status is RecordingStatus.RECORDING

    def _on_stream_data(self, event: StreamDataEvent) -> None:
        """Record a frame if it is from the stream of this session.

        :param event: The stream data, and the user and stream it is from.
        """
        if event.uid != self.recording.user.unique_id:
            return  # not our user

        register = event.stream.register
        if not (
            isinstance(register, ActorStreamRegister)
            and isinstance(event.data, ActorStreamData)
        ):
            return

        if register.origin_stream_id != self.recording.stream.origin_stream_id:
            return

        if not self.is_recording:
            return

        self.recording.frames.append(event.data)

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

    def __init__(self, server: RoRConnection, recording: Recording) -> None:
        """Create a session. It sends nothing until it's played.

        :param server: The connection to play the recording on.
        :param recording: The recording to play. It isn't changed.
        """
        self.server = server
        self.recording = recording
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
        own, so a step can come while an earlier one is still sending."""
        if self._status is PlaybackStatus.PLAYING:
            self._time_delta += event.delta

            if self._is_sending:
                return

            exp_delta = (self.curr_frame.time - self.last_frame.time) / 1000

            if self._time_delta >= exp_delta:
                self._time_delta = 0

                if self._stream_id is None:
                    raise StreamRecordingError('ERROR-NO_STREAM_ID')

                # Sending replaces the time, which the next loop still needs.
                frame = self.curr_frame.model_copy()

                # advance 1 frame in index
                self._last_frame_idx = self._curr_frame_idx
                self._curr_frame_idx += 1
                frame_count = len(self.recording.frames)
                if self._curr_frame_idx >= frame_count:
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
            raise StreamRecordingError('ERROR-NO_STREAM_ID')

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
                folder.glob('*.rec'),
                key=lambda f: f.stat().st_mtime
            ).name
        except ValueError:
            last_recording = None

        self.last_recording: str | None = last_recording

        self.server = server
        self.playlist: list[PlaybackSession] = []
        self.recordings: dict[tuple[int, int], RecordingSession] = {}
        """The active recordings, by user id and stream id."""

    @property
    def available_recordings(self) -> list[Path]:
        """Get a list of all available recordings."""
        return list(self._folder.glob('*.rec'))

    def start_recording(
        self,
        uid: int,
        stream_id: int,
        filename: Path | None = None,
    ) -> None:
        """Start recording a stream of any player.

        :param uid: The user who owns the stream.
        :param stream_id: The stream to record.
        :param filename: The filename of the recording, or None for one with
        the ids and the time.
        :raises StreamRecordingError: If the stream can't be recorded, or
        already is.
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
            filename=filename or Path()
        )
        session = RecordingSession(self.server, recording)
        self.recordings[key] = session
        session.start()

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
            raise StreamRecordingError(f'ERROR-NO_RECORDINGS_FOR_USER-{uid}')

        if sid is None:
            return list(sessions.values())

        if sid not in sessions:
            raise StreamRecordingError(
                f'ERROR-NO_RECORDINGS_FOR_STREAM-{sid}'
            )

        return [sessions[sid]]

    def stop_recording(self, uid: int, sid: int | None = None) -> str:
        if sid is None:
            users = self.server.users
            register = users.get_current_stream(users[uid]).register
            # The user can be in another user's vehicle.
            uid = register.origin_source_id
            sid = register.origin_stream_id

        [session] = self._find_recordings(uid, sid)

        # Saving can fail, such as when nothing was recorded.
        del self.recordings[uid, sid]
        session.stop()
        session.recording.save(self._folder)

        self.last_recording = session.recording.filename.name
        return self.last_recording

    def end_session(self) -> None:
        """Stop every playback, and stop and save every recording, after the
        connection ended. The user and stream ids mean nothing on the next
        connection."""
        for playback in self.playlist:
            playback.end()
        self.playlist.clear()

        for session in self.recordings.values():
            recording = session.recording
            try:
                session.stop()
                if not recording.frames:
                    continue
                recording.save(self._folder)
            except Exception:
                # The bot still has to reconnect.
                logger.exception(
                    '[REC] Could not save recording %s',
                    recording.filename
                )
            else:
                self.last_recording = recording.filename.name
        self.recordings.clear()

    def pause_recording(self, uid: int, stream_id: int | None = None) -> None:
        for session in self._find_recordings(uid, stream_id):
            session.pause()

    def resume_recording(self, uid: int, stream_id: int | None = None) -> None:
        for session in self._find_recordings(uid, stream_id):
            session.resume()

    async def play_recording(self, filename: str | None) -> None:
        if filename is None:
            if self.last_recording is None:
                raise StreamRecordingError('ERROR-NO_RECORDING_FOUND')
            filename = self.last_recording

        recording = None
        with contextlib.suppress(Exception):
            recording = Recording.load(self._folder, filename)

        if recording is None:
            raise StreamRecordingError('ERROR-NO_RECORDING_FOUND')

        playback = PlaybackSession(self.server, recording)
        await playback.play()
        self.playlist.append(playback)

    def pause_playback(self, stream_id: int | None = None) -> None:
        for playback in self.playlist:
            if stream_id is None or playback.stream_id == stream_id:
                playback.pause()

    def resume_playback(self, stream_id: int | None = None) -> None:
        for playback in self.playlist:
            if stream_id is None or playback.stream_id == stream_id:
                playback.resume()

    async def stop_playback(self, stream_id: int | None = None) -> None:
        stopping = [
            playback for playback in self.playlist
            if stream_id is None or playback.stream_id == stream_id
        ]
        for playback in stopping:
            # Another stop, or the end of the connection, can come first.
            if playback in self.playlist:
                self.playlist.remove(playback)
                await playback.stop()
