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

from ror_server_bot import PROJECT_DIRECTORY, RORNET_VERSION
from ror_server_bot.logging import pformat

from .commands import CommandError
from .events import FrameStepEvent, StreamDataEvent
from .models import ActorStreamData, ActorStreamRegister, UserInfo
from .ror_connection import RoRConnection

__version__ = '0.2.0'

READABLE_VERSIONS = ('0.1.0', __version__)
"""The format versions that can be loaded. 0.2.0 renamed two fields of
`ActorStreamData`, which recordings only store as packed bytes, so files in
the 0.1.0 format have the same layout.

In both versions, the stream of an older file can also have a position, a
rotation and an actor type. Nothing needs them, so they're ignored."""

logger = logging.getLogger(__name__)

RECORDINGS_PATH = PROJECT_DIRECTORY / 'recordings'
RECORDINGS_PATH.mkdir(exist_ok=True)


class StreamRecordingError(CommandError):
    """Raised when there is an error with the stream recording."""


def resolve_recording(filename: str) -> Path:
    """Find the path of a recording. The filename can come from chat, so
    only a bare name that is safe on every platform is accepted.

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
    path = (RECORDINGS_PATH / filename).resolve()
    if path.parent != RECORDINGS_PATH.resolve():
        raise StreamRecordingError('ERROR-INVALID_FILENAME')

    return path


class RecordingStatus(Enum):
    """The status of a recording."""

    NONE = auto()
    """No recording is happening."""
    RECORDING = auto()
    PAUSED = auto()
    STOPPED = auto()


class PlaybackStatus(Enum):
    NONE = auto()
    """No playback is happening."""
    STOPPED = auto()
    PAUSED = auto()
    PLAYING = auto()


class Recording(BaseModel):
    # `hide_input_in_errors` has to be set here too, because the setting on
    # `UserInfo` doesn't apply when it is validated as part of a recording.
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        hide_input_in_errors=True,
    )

    server: RoRConnection
    user: UserInfo
    stream: ActorStreamRegister
    frames: list[bytes] = Field(default_factory=list)
    filename: Path = Field(default_factory=Path)

    _playback: PlaybackStatus = PlaybackStatus.NONE
    _recording: RecordingStatus = RecordingStatus.NONE
    _time_delta: float = 0.0
    _last_frame_idx: int = 0
    _curr_frame_idx: int = 0
    _stream_id: int | None = None
    _is_sending: bool = False

    @model_validator(mode='after')
    def _default_filename(self) -> Self:
        if self.filename == Path():
            time = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
            uid = self.user.unique_id
            sid = self.stream.origin_stream_id
            self.filename = Path(f'{uid:04d}-{sid:02d}-{time}.rec')
        return self

    @property
    def playback(self) -> PlaybackStatus:
        return self._playback

    @property
    def is_recording(self) -> bool:
        return self._recording is RecordingStatus.RECORDING

    @property
    def full_path(self) -> Path:
        return RECORDINGS_PATH / self.filename

    @property
    def stream_id(self) -> int | None:
        """Gets the stream id of the recording when it is being played."""
        return self._stream_id

    @property
    def curr_frame(self) -> ActorStreamData:
        """Gets the current frame of the recording."""
        return ActorStreamData.from_bytes(self.frames[self._curr_frame_idx])

    @property
    def last_frame(self) -> ActorStreamData:
        """Gets the last frame of the recording."""
        return ActorStreamData.from_bytes(self.frames[self._last_frame_idx])

    @classmethod
    def load(cls, filename: str, server: RoRConnection) -> Self:
        """Load a recording from a file.

        :param filename: The filename of the recording to load.
        :param server: The connection to play the recording on.
        :return: The loaded recording.
        """
        recording_path = resolve_recording(filename)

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
            bytes.fromhex(frame) for frame in recording['frames']
        ]

        return cls(server=server, **recording)

    def __str__(self) -> str:
        return pformat(self)

    def _on_stream_data(self, event: StreamDataEvent) -> None:
        """Record a stream. This is a callback for the RoRConnection. It is
        called when stream data is received.

        :param event: The stream data, and the user and stream it is from.
        """
        if event.uid != self.user.unique_id:
            return  # not our user

        register = event.stream.register
        if not (
            isinstance(register, ActorStreamRegister)
            and isinstance(event.data, ActorStreamData)
        ):
            return

        if register.origin_stream_id != self.stream.origin_stream_id:
            return

        if not self.is_recording:
            return

        self.frames.append(event.data.pack())

    async def _on_frame_step(self, event: FrameStepEvent) -> None:
        """Send the next frame if it is due. Each step runs as a task of its
        own, so a step can come while an earlier one is still sending."""
        if self._playback is PlaybackStatus.PLAYING:
            self._time_delta += event.delta

            if self._is_sending:
                return

            exp_delta = (self.curr_frame.time - self.last_frame.time) / 1000

            if self._time_delta >= exp_delta:
                self._time_delta = 0

                if self._stream_id is None:
                    raise StreamRecordingError('ERROR-NO_STREAM_ID')

                frame = self.curr_frame

                # advance 1 frame in index
                self._last_frame_idx = self._curr_frame_idx
                self._curr_frame_idx += 1
                if self._curr_frame_idx > len(self.frames) - 1:
                    self._curr_frame_idx = 1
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

    def save(self) -> None:
        """Save the recording to a file, without the user's token and
        password."""
        if not self.frames:
            raise StreamRecordingError('ERROR-NO_DATA_RECORDED')

        logger.info('[REC] Saving recording %s', self.filename)

        recording = self.model_dump(mode='json', exclude={'server', 'frames'})
        # Playback doesn't need these, but loading expects the fields.
        recording['user'] |= {'user_token': '', 'server_password': ''}
        recording['frames'] = [frame.hex() for frame in self.frames]

        data = {
            'version': __version__,
            'protocol': RORNET_VERSION,
            'recording': recording
        }

        with open(self.full_path, 'wb') as file:
            file.write(json.dumps(data).encode())

    def start_recording(self) -> None:
        """Start recording. This will attach a listener to the RoRConnection
        to record the stream data.
        """
        logger.info('[REC] Starting recording %s', self.filename)
        self._recording = RecordingStatus.RECORDING
        self.server.on(StreamDataEvent, self._on_stream_data)

    def pause_recording(self) -> None:
        """Pause recording."""
        logger.info('[REC] Pausing recording %s', self.filename)
        self._recording = RecordingStatus.PAUSED

    def resume_recording(self) -> None:
        """Unpause recording."""
        logger.info('[REC] Resuming recording %s', self.filename)
        self._recording = RecordingStatus.RECORDING

    def stop_recording(self) -> None:
        """Stop recording. This will remove the listener from the RoRConnection
        that was recording the stream data.
        """
        logger.info('[REC] Stopping recording %s', self.filename)
        self._recording = RecordingStatus.STOPPED

        logger.debug('[REC] Data %s', self)

        self.server.remove_listener(StreamDataEvent, self._on_stream_data)

    async def play(self) -> None:
        """Play the recording. This will stream the recording to the
        server."""
        logger.info('[REC] Playing recording %s', self.filename)

        self._playback = PlaybackStatus.PLAYING
        self._stream_id = await self.server.register_stream(self.stream)
        self.server.on(FrameStepEvent, self._on_frame_step)

    def pause_playback(self) -> None:
        """Pause playback."""
        logger.info('[REC] Pausing playback %s', self.filename)
        self._playback = PlaybackStatus.PAUSED

    def resume_playback(self) -> None:
        """Resume playback."""
        logger.info('[REC] Resuming playback %s', self.filename)
        self._playback = PlaybackStatus.PLAYING

    async def stop_playback(self) -> None:
        logger.info('[REC] Stopping playback %s', self.filename)

        self.pause_playback()

        if self._stream_id is None:
            raise StreamRecordingError('ERROR-NO_STREAM_ID')

        await self.server.unregister_stream(self._stream_id)
        self.server.remove_listener(FrameStepEvent, self._on_frame_step)


class UserRecordings(dict[int, Recording]):
    def __init__(self, uid: int) -> None:
        self.uid = uid
        super().__init__()

    def __str__(self) -> str:
        return pformat(self)

    def start_recording(
        self,
        server: RoRConnection,
        user: UserInfo,
        stream: ActorStreamRegister,
        filename: Path | None = None,
    ) -> None:
        """Start recording for the given user and stream.

        :param server: The connection that receives the stream.
        :param user: The user info for the user to record.
        :param stream: The stream to record.
        :param filename: The filename to save the recording to.
        """
        if stream.origin_source_id != user.unique_id:
            raise StreamRecordingError('ERROR-STREAM_USER_MISMATCH')

        # Replacing the other recording would leave its listener behind.
        if stream.origin_stream_id in self:
            raise StreamRecordingError('ERROR-ALREADY_RECORDING')

        if filename is not None:
            recording = Recording(
                server=server,
                user=user,
                stream=stream,
                filename=filename
            )
        else:
            recording = Recording(server=server, user=user, stream=stream)

        self[stream.origin_stream_id] = recording

        recording.start_recording()

    def pause_recording(self, sid: int | None = None) -> None:
        """Pause recording. If sid is None, then all recordings for the
        user will be paused. Otherwise, only the recording with the
        given sid will be paused.

        :param sid: The stream id of the recording to pause,
        defaults to None
        """
        recordings = self.values() if sid is None else [self[sid]]

        for recording in recordings:
            recording.pause_recording()

    def resume_recording(self, sid: int | None = None) -> None:
        """Unpause recording. If sid is None, then all recordings for the
        user will be unpaused. Otherwise, only the recording with the
        given sid will be unpaused.

        :param sid: The stream id of the recording to unpause,
        defaults to None
        """
        recordings = self.values() if sid is None else [self[sid]]

        for recording in recordings:
            recording.resume_recording()

    def stop_recording(self, sid: int | None = None) -> Recording:
        """Stop recording. If sid is None, then all recordings for the
        user will be stopped. Otherwise, only the recording with the
        given sid will be stopped.

        :param sid: The stream id of the recording to stop,
        defaults to None
        :return: The last recording that was stopped.
        """
        recordings = list(self.values()) if sid is None else [self[sid]]

        for recording in recordings:
            # Saving can fail, such as when nothing was recorded.
            self.pop(recording.stream.origin_stream_id)
            recording.stop_recording()
            recording.save()

        return recordings[-1]


class StreamRecorder:
    def __init__(self, server: RoRConnection) -> None:
        try:
            last_recording = max(
                RECORDINGS_PATH.glob('*.rec'),
                key=lambda f: f.stat().st_mtime
            ).name
        except ValueError:
            last_recording = None

        self.last_recording: str | None = last_recording

        self.server = server
        self.playlist: list[Recording] = []
        self.recordings: dict[int, UserRecordings] = {}
        """A dictionary of active recordings for each user."""

    def __str__(self) -> str:
        return pformat(self)

    @property
    def available_recordings(self) -> list[Path]:
        """Get a list of all available recordings."""
        return list(RECORDINGS_PATH.glob('*.rec'))

    def start_recording(
        self,
        user: UserInfo,
        stream_id: int,
        filename: Path | None = None,
    ) -> None:
        stream = (
            self.server.users[user.unique_id].get_stream(stream_id).register
        )

        if not isinstance(stream, ActorStreamRegister):
            raise StreamRecordingError(
                'You can only record actor streams...'
            )

        if stream.origin_source_id != user.unique_id:
            raise StreamRecordingError(
                'You can only record your own streams...'
            )

        if user.unique_id != stream.origin_source_id:
            raise StreamRecordingError(
                'User and stream origin source id mismatch'
            )

        user_recordings = self.recordings.setdefault(
            user.unique_id,
            UserRecordings(user.unique_id)
        )

        user_recordings.start_recording(self.server, user, stream, filename)

    def stop_recording(self, uid: int, sid: int | None = None) -> str:
        if sid is None:
            users = self.server.users
            register = users.get_current_stream(users[uid]).register
            # The user can be in another user's vehicle.
            uid = register.origin_source_id
            sid = register.origin_stream_id

        if uid not in self.recordings:
            raise StreamRecordingError(f'ERROR-NO_RECORDINGS_FOR_USER-{uid}')

        user_recordings = self.recordings[uid]

        if sid not in user_recordings:
            raise StreamRecordingError(
                f'ERROR-NO_RECORDINGS_FOR_STREAM-{sid}'
            )

        self.last_recording = user_recordings.stop_recording(sid).filename.name

        if not user_recordings:
            self.recordings.pop(uid)

        return self.last_recording

    def end_session(self) -> None:
        """Stop every playback, and stop and save every recording, after the
        connection ended. The user and stream ids mean nothing on the next
        connection."""
        for playback in self.playlist:
            playback.pause_playback()
            self.server.remove_listener(
                FrameStepEvent,
                playback._on_frame_step
            )
        self.playlist.clear()

        for user_recordings in self.recordings.values():
            for recording in user_recordings.values():
                try:
                    recording.stop_recording()
                    if not recording.frames:
                        continue
                    recording.save()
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
        if uid not in self.recordings:
            raise StreamRecordingError(f'ERROR-NO_RECORDINGS_FOR_USER-{uid}')

        if stream_id is not None and stream_id not in self.recordings[uid]:
            raise StreamRecordingError(
                f'ERROR-NO_RECORDINGS_FOR_STREAM-{stream_id}'
            )

        self.recordings[uid].pause_recording(stream_id)

    def resume_recording(self, uid: int, stream_id: int | None = None) -> None:
        if uid not in self.recordings:
            raise StreamRecordingError(f'ERROR-NO_RECORDINGS_FOR_USER-{uid}')

        if stream_id is not None and stream_id not in self.recordings[uid]:
            raise StreamRecordingError(
                f'ERROR-NO_RECORDINGS_FOR_STREAM-{stream_id}'
            )

        self.recordings[uid].resume_recording(stream_id)

    async def play_recording(self, filename: str | None) -> None:
        if filename is None:
            if self.last_recording is None:
                raise StreamRecordingError('ERROR-NO_RECORDING_FOUND')
            filename = self.last_recording

        recording = None
        with contextlib.suppress(Exception):
            recording = Recording.load(filename, self.server)

        if recording is None:
            raise StreamRecordingError('ERROR-NO_RECORDING_FOUND')

        await recording.play()
        self.playlist.append(recording)

    def pause_playback(self, stream_id: int | None = None) -> None:
        for recording in self.playlist:
            if stream_id is None or recording.stream_id == stream_id:
                recording.pause_playback()

    def resume_playback(self, stream_id: int | None = None) -> None:
        for recording in self.playlist:
            if stream_id is None or recording.stream_id == stream_id:
                recording.resume_playback()

    async def stop_playback(self, stream_id: int | None = None) -> None:
        for recording in self.playlist:
            if stream_id is None or recording.stream_id == stream_id:
                await recording.stop_playback()
                self.playlist.remove(recording)
