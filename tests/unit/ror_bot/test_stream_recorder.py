import asyncio
import json
import logging
import os
import pickle
import struct
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, call, MagicMock, Mock

import pytest
from pyee.asyncio import AsyncIOEventEmitter

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import RoRClient, stream_recorder
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    AuthStatus,
    StreamType,
)
from ror_server_bot.ror_bot.events import (
    ChatEvent,
    FrameStepEvent,
    StreamDataEvent,
    StreamUnregisterEvent,
    UserLeaveEvent,
)
from ror_server_bot.ror_bot.models import (
    ActorStreamData,
    ActorStreamRegister,
    CharacterStreamRegister,
    ChatStreamRegister,
    StreamRegister,
    UserInfo,
)
from ror_server_bot.ror_bot.ror_connection import RoRConnection
from ror_server_bot.ror_bot.stream_recorder import (
    EmptyRecordingError,
    FilenameTakenError,
    InvalidFilenameError,
    PlaybackSession,
    PlaybackStatus,
    Recording,
    RecordingNotFoundError,
    RecordingProtocolError,
    RecordingSession,
    RecordingVersionError,
    StreamRecorder,
    StreamRecordingError,
    UnreadableRecordingError,
)
from ror_server_bot.ror_bot.user import Stream, User
from ror_server_bot.ror_bot.user_registry import UserRegistry

UID = 1
BOT_UID = 9
SID = 10

TOKEN = 'FAKE-TOKEN'  # noqa: S105
PASSWORD = 'FAKE-PASSWORD'  # noqa: S105

CHAT_REGISTER = ChatStreamRegister(
    type=StreamType.CHAT,
    status=0,
    origin_source_id=UID,
    origin_stream_id=SID,
    name='chat',
    reg_data='',
)

def make_actor_data(time: int) -> ActorStreamData:
    """Make the data of a vehicle that is parked"""
    return ActorStreamData.from_bytes(
        struct.pack('<ifffifffII3f', time, *[0] * 9, 4, 5, 6)
    )


FRAME = make_actor_data(0)

RECORDING_0_1_0 = {
    'version': '0.1.0',
    'protocol': 'RoRnet_2.45',
    'recording': {
        'user': {
            'unique_id': 1,
            'auth_status': 4,
            'slot_num': -1,
            'color_num': -1,
            'username': 'user',
            'user_token': '',
            'server_password': '',
            'language': 'en-US',
            'client_name': 'RoR',
            'client_version': '2022.12',
            'client_guid': '',
            'session_type': 'normal',
            'session_options': '',
        },
        'stream': {
            'type': 0,
            'status': 0,
            'origin_source_id': 1,
            'origin_stream_id': 10,
            'name': 'truck.truck',
            'buffer_size': 0,
            'timestamp': 0,
            'skin': '',
            'section_config': '',
            'actor_type': 'truck',
            'position': {'x': 1.5, 'y': -2.25, 'z': 512.125},
            'rotation': 0.0,
        },
        'filename': 'old.rec',
        'frames': [FRAME.pack().hex()],
    },
}
"""A file as the code before format version 0.2.0 wrote it"""


def fail_unpickling() -> None:
    pytest.fail('The recording was unpickled')


class UnpicklingTrap:
    """Fails the test when it's unpickled"""

    def __reduce__(self) -> tuple[Callable[[], None], tuple[()]]:
        return fail_unpickling, ()


LEGACY_RECORDING = pickle.dumps({
    'filename': 'FAKE',
    'active': False,
    'playInfo': {'protocol': 'RoRnet_2.43', 'count': 1},
    'user': UnpicklingTrap(),
    'stream': UnpicklingTrap(),
    'data': [UnpicklingTrap()],
})
"""A file in the format of the legacy bot"""

REJECTED_NAMES = [
    # Path traversal
    '..\\x.rec',
    '../x.rec',
    '..\\recordings\\plain.rec',
    '../recordings/plain.rec',
    # Absolute and drive-relative paths
    '/etc/x.rec',
    'C:\\x.rec',
    'C:x.rec',
    '\\x.rec',
    # UNC and device paths
    '\\\\server\\share\\x.rec',
    '//server/share/x.rec',
    '\\\\?\\C:\\x.rec',
    '\\\\.\\NUL',
    # Subfolders, and paths that normalize to a plain name
    'sub/x.rec',
    'sub\\x.rec',
    './plain.rec',
    '.\\plain.rec',
    'plain.rec/',
    'plain.rec\\',
    # Alternate data streams
    'plain.rec:s',
    'plain.rec::$DATA',
    # Reserved device names
    'NUL',
    'nul.rec',
    'NUL .rec',
    'CON.tar.rec',
    'COM1.rec',
    'COM\xb9.rec',
    'CONIN$',
    'CONOUT$.rec',
    # Trailing dots and spaces, which Windows ignores
    'plain.rec.',
    'plain.rec ',
    # Characters that can't be printed
    'plain.rec\0',
    'plain\n.rec',
    'plain\x85.rec',
    'plain\u202e.rec',
    'plain\ud800.rec',
    # Not a file
    '',
    '.',
    '..',
    # Longer than a filename on Linux can be
    'x' * 252,
    'é' * 126 + '.rec',
]


@pytest.fixture
def recordings(tmp_path: Path) -> Path:
    """An empty recordings folder"""
    folder = tmp_path / 'recordings'
    folder.mkdir()
    return folder


@pytest.fixture
def connection() -> Mock:
    """A connection with one user, which registers every stream"""
    connection = Mock(spec=RoRConnection)
    connection.register_stream.return_value = SID
    connection.unique_id = BOT_UID
    connection.users = {UID: Mock(spec=User)}
    return connection


@pytest.fixture
def emitter(connection: Mock) -> AsyncIOEventEmitter:
    """The real event emitter that the connection registers listeners on"""
    real = RoRConnection(
        username='', user_token='', password='', host='', port=0
    )
    connection.on = real.on
    connection.remove_listener = real.remove_listener
    return real._event_emitter


def add_stream(
    connection: Mock,
    user: UserInfo,
    register: StreamRegister
) -> None:
    """Add a stream, and the user who owns it, to the connection"""
    if not isinstance(connection.users, UserRegistry):
        connection.users = UserRegistry()
    connection.users.update(user)
    connection.users[user.unique_id].add_stream(register)


def save_recording(path: Path) -> None:
    """Save a recording that can be loaded and played to any path"""
    Recording(
        user=UserInfo(
            unique_id=UID,
            auth_status=AuthStatus.MOD,
            username='user',
            user_token='',
            server_password='',
            language='en-US',
            client_name='RoR',
            client_version='2022.12',
            client_guid='',
            session_type='normal',
            session_options='',
        ),
        stream=ActorStreamRegister(
            type=StreamType.ACTOR,
            status=ActorStreamStatus(0),
            origin_source_id=UID,
            origin_stream_id=SID,
            name='truck.truck',
            buffer_size=0,
            timestamp=0,
            skin='',
            section_config='',
        ),
        frames=[FRAME],
        filename=Path(path.name),
    ).save(path.parent)


def save_old_recording(path: Path) -> None:
    """Save a recording the way older versions did, with the secrets"""
    save_recording(path)
    data = json.loads(path.read_bytes())
    data['recording']['user'] |= {
        'user_token': TOKEN,
        'server_password': PASSWORD,
    }
    path.write_bytes(json.dumps(data).encode())


def plant_recordings(folder: Path) -> None:
    """Save recordings where the rejected names could lead, so that a name
    isn't rejected only because its file is missing"""
    (folder / 'sub').mkdir()
    for path in (
        folder / 'plain.rec',
        folder / 'sub' / 'x.rec',
        folder.parent / 'x.rec',
    ):
        save_recording(path)

    if os.name == 'posix':
        # Most of the names that Windows treats specially are ordinary here.
        for name in REJECTED_NAMES:
            if (
                name.isprintable()
                and '/' not in name
                and name.strip('.')
                and len(name.encode()) <= 255
            ):
                save_recording(folder / name)


def test_import_writes_nothing() -> None:
    code = """
import sys

def check(event, args):
    if event == 'os.mkdir' or event == 'open' and args[2] & WRITE_FLAGS:
        raise AssertionError((event, *args))

import os
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT
sys.addaudithook(check)
import ror_server_bot.ror_bot.stream_recorder
"""
    # With `-B`, Python doesn't write bytecode.
    subprocess.run(  # noqa: S603
        [sys.executable, '-B', '-c', code],
        check=True
    )


async def assert_rejected(
    recordings: Path,
    name: str,
    connection: Mock
) -> None:
    """Check that neither way to load a recording accepts the name"""
    with pytest.raises(InvalidFilenameError):
        Recording.load(recordings, name)

    recorder = StreamRecorder(connection, recordings)
    with pytest.raises(InvalidFilenameError):
        await recorder.play_recording(name)

    assert not recorder.playlist
    connection.register_stream.assert_not_called()


@pytest.mark.parametrize('name', [
    'plain.rec',
    '0001-10-2026-12-24_12-00-00.rec',
    'été 1.rec',
])
async def test_plays_plain_name(
    recordings: Path,
    connection: Mock,
    name: str
) -> None:
    save_recording(recordings / name)

    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording(name)

    [playback] = recorder.playlist
    assert playback.status is PlaybackStatus.PLAYING
    assert playback.recording.frames == [FRAME]


@pytest.mark.parametrize('name', REJECTED_NAMES, ids=ascii)
async def test_rejects_name(
    recordings: Path,
    connection: Mock,
    name: str
) -> None:
    plant_recordings(recordings)

    await assert_rejected(recordings, name, connection)


async def test_rejects_absolute_path(
    recordings: Path,
    connection: Mock
) -> None:
    plant_recordings(recordings)

    for path in recordings.parent / 'x.rec', recordings / 'plain.rec':
        await assert_rejected(recordings, str(path), connection)


async def test_rejects_symlink_out_of_folder(
    recordings: Path,
    connection: Mock
) -> None:
    plant_recordings(recordings)
    try:
        (recordings / 'link.rec').symlink_to(recordings.parent / 'x.rec')
    except OSError:
        if os.name != 'nt':
            raise
        pytest.skip('Windows needs a privilege to create symlinks')

    await assert_rejected(recordings, 'link.rec', connection)


async def test_missing_recording(recordings: Path, connection: Mock) -> None:
    recorder = StreamRecorder(connection, recordings)
    with pytest.raises(RecordingNotFoundError):
        await recorder.play_recording('missing.rec')


async def test_plays_every_recording_that_is_listed(
    recordings: Path,
    connection: Mock
) -> None:
    for name in 'TRUCK.REC', 'plain.rec', '.rec':
        save_recording(recordings / name)
    recorder = StreamRecorder(connection, recordings)

    # Only Windows ignores the case of the extension.
    listed = {path.name for path in recorder.available_recordings}
    assert listed - {'TRUCK.REC'} == {'plain.rec', '.rec'}
    assert ('TRUCK.REC' in listed) is (os.name == 'nt')
    for name in listed:
        playback = await recorder.play_recording(name)
        assert playback.recording.filename == Path(name)


async def test_plays_latest_recording_after_restart(
    recordings: Path,
    connection: Mock
) -> None:
    for name, modified in ('old.rec', 1), ('new.rec', 3), ('mid.rec', 2):
        save_recording(recordings / name)
        os.utime(recordings / name, (modified, modified))

    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording(None)

    assert recorder.last_recording == 'new.rec'
    assert len(recorder.playlist) == 1


async def test_plays_recording_that_just_stopped(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    add_stream(connection, source.user, source.stream)

    new_frame = make_actor_data(1)
    recorder = StreamRecorder(connection, recordings)
    recorder.start_recording(UID, SID)
    recorder.recordings[UID, SID].recording.frames.append(new_frame)
    name = await recorder.stop_recording(UID, SID)
    await recorder.play_recording(None)

    assert (recordings / name).is_file()
    assert recorder.last_recording == name
    assert recorder.playlist[0].recording.frames == [new_frame]


async def test_saved_file_has_no_secrets(
    recordings: Path,
    connection: Mock
) -> None:
    save_old_recording(recordings / 'old.rec')
    source = Recording.load(recordings, 'old.rec')
    add_stream(connection, source.user, source.stream)

    recorder = StreamRecorder(connection, recordings)
    recorder.start_recording(UID, SID)
    recorder.recordings[UID, SID].recording.frames.append(FRAME)
    name = await recorder.stop_recording(UID, SID)

    # An old recording that is saved again
    source.filename = Path('again.rec')
    source.save(recordings)

    for saved in name, 'again.rec':
        contents = (recordings / saved).read_text()
        assert TOKEN not in contents
        assert PASSWORD not in contents
    # The user in the session keeps them.
    assert source.user.user_token == TOKEN
    assert source.user.server_password == PASSWORD

    loaded = Recording.load(recordings, name)
    assert loaded.stream == source.stream
    assert loaded.frames == [FRAME]


async def test_plays_old_recording(recordings: Path, connection: Mock) -> None:
    path = recordings / 'old.rec'
    save_old_recording(path)
    contents = path.read_bytes()

    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording('old.rec')

    assert recorder.playlist[0].recording.frames == [FRAME]
    assert path.read_bytes() == contents


def test_loads_previous_format_version(
    recordings: Path,
    connection: Mock
) -> None:
    (recordings / 'old.rec').write_text(json.dumps(RECORDING_0_1_0))

    recording = Recording.load(recordings, 'old.rec')
    assert recording.format_version == '0.1.0'
    assert recording.user.username == 'user'
    assert recording.stream.name == 'truck.truck'
    assert recording.frames == [FRAME]


def test_saves_current_format_version(recordings: Path) -> None:
    path = recordings / 'new.rec'
    save_recording(path)
    assert json.loads(path.read_bytes())['version'] == '0.2.0'


@pytest.mark.parametrize('version', ['0.0.9', '0.3.0', '1.0'])
def test_rejects_other_format_version(recordings: Path, version: str) -> None:
    path = recordings / 'other.rec'
    save_recording(path)
    data = json.loads(path.read_bytes())
    # Another version can also store the rest in another way.
    path.write_text(json.dumps({'version': version, 'data': data}))

    with pytest.raises(RecordingVersionError) as error:
        Recording.load(recordings, 'other.rec')
    assert str(error.value) == (
        f'That recording has format version {version}, but the current one '
        'is 0.2.0'
    )


@pytest.mark.parametrize('protocol', ['RoRnet_2.44', 'RoRnet_2.46'])
def test_rejects_other_protocol(recordings: Path, protocol: str) -> None:
    path = recordings / 'other.rec'
    path.write_text(json.dumps(RECORDING_0_1_0 | {'protocol': protocol}))

    with pytest.raises(RecordingProtocolError) as error:
        Recording.load(recordings, 'other.rec')
    assert str(error.value) == (
        f'That recording is from {protocol}, but the current version is '
        'RoRnet_2.45'
    )


def test_frame_layout_belongs_to_format_version() -> None:
    # If this fails, older recordings need another way to load, and
    # RECORDING_FORMAT_VERSION and READABLE_VERSIONS have to change too.
    assert ActorStreamData.STRUCT_FORMAT == '<ifffifffII3f'


def test_rejects_empty_recording(recordings: Path) -> None:
    data = json.loads(json.dumps(RECORDING_0_1_0))
    data['recording']['frames'] = []
    (recordings / 'empty.rec').write_text(json.dumps(data))

    with pytest.raises(EmptyRecordingError):
        Recording.load(recordings, 'empty.rec')


def test_folder_is_unreadable(recordings: Path) -> None:
    (recordings / 'folder.rec').mkdir()

    with pytest.raises(UnreadableRecordingError):
        Recording.load(recordings, 'folder.rec')


UNREADABLE = {
    'empty file': b'',
    'binary': b'\x80\x04\x95FAKE',
    'legacy recording': LEGACY_RECORDING,
    'text': b'FAKE',
    'nested too deeply': b'[' * 200_000,
    'long number': b'1' * 5000,
    'array': b'["version", "FAKE"]',
    'string': b'"version FAKE"',
    'null': b'null',
    **{
        f'{key}={value!r}': json.dumps(
            RECORDING_0_1_0 | {key: value}
        ).encode()
        for key, value in (
            ('version', None),
            ('version', ['0.1.0']),
            ('version', 'FAKE'),
            ('version', '0.1.0\n'),
            ('version', '1' * 40),
            ('protocol', None),
            ('protocol', 'FAKE'),
            ('protocol', 'RoRnet_FAKE'),
            ('recording', None),
            ('recording', ['FAKE']),
            ('recording', {'frames': ''}),
            ('recording', {'frames': {}}),
            ('recording', {'frames': {}, 'user': 'FAKE'}),
            ('recording', {'frames': ['FAKE']}),
            ('recording', {'frames': [5]}),
            ('recording', {'frames': ['00']}),
            ('recording', {'frames': [FRAME.pack().hex()], 'user': 'FAKE'}),
        )
    },
    **{
        f'no {key}': json.dumps({
            other: value for other, value in RECORDING_0_1_0.items()
            if other != key
        }).encode()
        for key in RECORDING_0_1_0
    },
}


def test_rejects_stream_that_cannot_be_sent(recordings: Path) -> None:
    data = json.loads(json.dumps(RECORDING_0_1_0))
    data['recording']['stream']['buffer_size'] = 2 ** 31
    (recordings / 'bad.rec').write_text(json.dumps(data))

    with pytest.raises(UnreadableRecordingError):
        Recording.load(recordings, 'bad.rec')


@pytest.mark.parametrize('contents', UNREADABLE.values(), ids=UNREADABLE)
async def test_unreadable_recording(
    recordings: Path,
    connection: Mock,
    caplog: pytest.LogCaptureFixture,
    contents: bytes
) -> None:
    (recordings / 'bad.rec').write_bytes(contents)
    caplog.set_level(logging.DEBUG)

    recorder = StreamRecorder(connection, recordings)
    with pytest.raises(UnreadableRecordingError) as error:
        await recorder.play_recording('bad.rec')

    assert error.value.__cause__ is error.value.__context__ is None
    assert 'Unreadable recording bad.rec' in caplog.text
    assert 'FAKE' not in f'{error.value!r} {caplog.text}'
    assert not recorder.playlist
    connection.register_stream.assert_not_called()


@pytest.mark.parametrize('version', ['0.1.0', '0.2.0'])
async def test_drops_stream_state_of_older_file(
    recordings: Path,
    connection: Mock,
    version: str
) -> None:
    path = recordings / 'old.rec'
    data = json.loads(json.dumps(RECORDING_0_1_0 | {'version': version}))
    frame = ActorStreamData.from_bytes(bytes(ActorStreamData.calc_size()))
    data['recording']['frames'] = [frame.pack().hex()]
    path.write_text(json.dumps(data))

    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording('old.rec')
    [playback] = recorder.playlist
    recording = playback.recording
    connection.register_stream.assert_awaited_once_with(recording.stream)
    await playback._on_frame_step(FrameStepEvent(0.1))
    connection.send_actor_stream_data.assert_awaited_once_with(SID, frame)

    path.unlink()
    recording.save(recordings)
    stream = json.loads(path.read_bytes())['recording']['stream']
    assert stream == recording.stream.model_dump(mode='json')
    assert not {'actor_type', 'position', 'rotation'} & stream.keys()


def test_ignores_stored_filename(recordings: Path) -> None:
    path = recordings / 'source.rec'
    outside = recordings.parent / 'outside.rec'
    save_recording(path)
    data = json.loads(path.read_bytes())

    for stored in str(outside), '../outside.rec':
        data['recording']['filename'] = stored
        path.write_text(json.dumps(data))

        recording = Recording.load(recordings, 'source.rec')
        assert recording.filename == Path('source.rec')
        path.unlink()
        recording.save(recordings)

        assert not outside.exists()
        saved = json.loads(path.read_bytes())['recording']
        assert saved['filename'] == 'source.rec'


async def test_rejects_unreadable_frame(
    recordings: Path,
    connection: Mock
) -> None:
    path = recordings / 'source.rec'
    save_recording(path)
    data = json.loads(path.read_bytes())
    data['recording']['frames'].append(b'frame'.hex())
    path.write_text(json.dumps(data))

    recorder = StreamRecorder(connection, recordings)
    with pytest.raises(UnreadableRecordingError):
        await recorder.play_recording('source.rec')

    connection.register_stream.assert_not_called()


@pytest.mark.parametrize(('key', 'message'), [
    ((UID, SID + 1), 'Could not find that stream'),
    ((UID + 1, SID), 'Could not find that stream'),
    ((UID, SID + 2), 'I can only record vehicles'),
    ((UID, SID + 3), 'I can only record vehicles'),
    ((BOT_UID, SID), "I can't record my own vehicles"),
])
async def test_refuses_to_record_a_stream(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    key: tuple[int, int],
    message: str
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    add_stream(connection, source.user, source.stream)
    add_stream(
        connection,
        source.user,
        CHAT_REGISTER.model_copy(update={'origin_stream_id': SID + 2})
    )
    add_stream(connection, source.user, CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=0,
        origin_source_id=UID,
        origin_stream_id=SID + 3,
        name='default',
        reg_data='',
    ))
    add_stream(
        connection,
        source.user.model_copy(update={'unique_id': BOT_UID}),
        source.stream.model_copy(update={'origin_source_id': BOT_UID})
    )
    recorder = StreamRecorder(connection, recordings)

    with pytest.raises(StreamRecordingError) as exc_info:
        recorder.start_recording(*key)

    assert str(exc_info.value) == message
    assert recorder.recordings == {}
    assert not emitter.listeners('stream_data')


async def test_stops_recording_of_current_stream(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    passenger_uid = UID + 1
    add_stream(connection, source.user, source.stream)
    connection.users.add(
        source.user.model_copy(update={'unique_id': passenger_uid})
    )
    connection.users[passenger_uid].set_current_stream(UID, SID)

    recorder = StreamRecorder(connection, recordings)
    recorder.start_recording(UID, SID)
    recorder.recordings[UID, SID].recording.frames.append(FRAME)
    await recorder.stop_recording(passenger_uid)

    assert not recorder.recordings


@pytest.mark.parametrize(('old', 'new'), [
    # A secret that is too long
    (TOKEN, TOKEN * 5),
    (PASSWORD, PASSWORD * 5),
    # A user without one of its fields, and a user that isn't an object
    ('"username"', '"other"'),
    ('"user": {', '"user": "FAKE-TOKEN", "other": {'),
    # A truncated file, and one that isn't UTF-8
    (']}}', ''),
    ('"frames"', '"\udcff"'),
])
def test_load_error_hides_secrets(
    recordings: Path,
    caplog: pytest.LogCaptureFixture,
    old: str,
    new: str
) -> None:
    path = recordings / 'old.rec'
    save_old_recording(path)
    contents = path.read_text()
    assert old in contents
    path.write_bytes(
        contents.replace(old, new).encode(errors='surrogateescape')
    )

    caplog.set_level(logging.DEBUG)
    with pytest.raises(UnreadableRecordingError) as error:
        Recording.load(recordings, 'old.rec')

    text = ''.join(traceback.format_exception(error.value))
    text += f'{error.value!r} {error.value.__context__!r} {caplog.text}'
    assert 'FAKE' not in text


@pytest.mark.parametrize(('name', 'reply'), [
    ('plain.rec', None),
    ('plain', None),
    ('./plain.rec', 'That is not a valid filename'),
    ('plain.rec/', 'That is not a valid filename'),
    ('../x.rec', 'That is not a valid filename'),
    ('missing.rec', 'Could not find that recording'),
    ('bad.rec', 'That file is unreadable, or not a recording'),
    ('legacy.rec', 'That file is unreadable, or not a recording'),
    (
        'format.rec',
        'That recording has format version 0.3.0, but the current one is 0.2.0'
    ),
    (
        'protocol.rec',
        (
            'That recording is from RoRnet_2.44, but the current version is '
            'RoRnet_2.45'
        ),
    ),
])
async def test_play_command(
    recordings: Path,
    connection: Mock,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    reply: str | None
) -> None:
    plant_recordings(recordings)
    for file, contents in (
        ('bad.rec', 'bad'),
        ('format.rec', json.dumps(RECORDING_0_1_0 | {'version': '0.3.0'})),
        (
            'protocol.rec',
            json.dumps(RECORDING_0_1_0 | {'protocol': 'RoRnet_2.44'})
        ),
    ):
        (recordings / file).write_text(contents)
    (recordings / 'legacy.rec').write_bytes(LEGACY_RECORDING)
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1', port=12000),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix='>',
    ), recordings)
    connection.users[UID].auth_status = AuthStatus.MOD
    client.server = connection
    client.stream_recorder = StreamRecorder(connection, recordings)
    send_error = AsyncMock()
    monkeypatch.setattr(client, 'send_error_reply', send_error)

    await client._on_chat(ChatEvent(UID, f'>playback play {name}'))

    assert bool(client.stream_recorder.playlist) is (reply is None)
    if reply is None:
        send_error.assert_not_awaited()
    else:
        send_error.assert_awaited_once_with(UID, reply)


async def test_recording_listens_to_events(
    recordings: Path,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host='127.0.0.1',
        port=12000,
    )
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    stream = Stream(recording.stream)
    other_stream = Stream(
        recording.stream.model_copy(update={'origin_stream_id': SID + 1})
    )
    data = make_actor_data(0)
    event = StreamDataEvent(UID, stream, data)
    recording.frames.clear()
    session = RecordingSession(connection, recording, Mock())

    session.start()
    for emitted in (
        event,
        StreamDataEvent(UID, stream, None),
        StreamDataEvent(UID + 1, stream, data),
        StreamDataEvent(UID, other_stream, data),
        StreamDataEvent(UID, Stream(CHAT_REGISTER), data),
    ):
        connection._emit(emitted)
    assert recording.frames == [data]
    # The emitter only logs a listener's error.
    assert '[EVENT] error' not in caplog.text

    session.stop()
    connection._emit(event)
    assert recording.frames == [data]
    assert '[REC] Data frames=1 ' in caplog.text
    assert 'frames=[' not in caplog.text


async def test_playback_listens_to_frame_steps(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    playback = PlaybackSession(connection, recording)

    await playback.play()
    connection.on.assert_called_once_with(
        FrameStepEvent,
        playback._on_frame_step
    )

    await playback.stop()
    connection.unregister_stream.assert_awaited_once_with(SID)
    connection.remove_listener.assert_called_once_with(
        FrameStepEvent,
        playback._on_frame_step
    )


async def test_controls_one_playback_by_its_stream(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    connection.register_stream.side_effect = [SID, SID + 1]
    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording('source.rec')
    await recorder.play_recording('source.rec')
    first, second = recorder.playlist

    recorder.pause_playback(SID + 1)
    assert first.status is PlaybackStatus.PLAYING
    assert second.status is PlaybackStatus.PAUSED
    recorder.resume_playback(SID + 1)
    assert second.status is PlaybackStatus.PLAYING

    await recorder.stop_playback(SID + 1)
    connection.unregister_stream.assert_awaited_once_with(SID + 1)
    assert recorder.playlist == [first]


async def test_playback_sends_frames_when_they_are_due(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    playback = PlaybackSession(connection, recording)
    frames = [make_actor_data(0), make_actor_data(100)]
    recording.frames[:] = frames
    await playback.play()

    # The first frame is due at once, and the second one after 0.1 seconds.
    # The next loop leaves out the first one, which has no time to wait.
    expected = [*frames, frames[1]]
    for sent in (1, 1, 2, 2, 3):
        await playback._on_frame_step(FrameStepEvent(0.0625))
        assert connection.send_actor_stream_data.await_args_list == [
            call(SID, frame) for frame in expected[:sent]
        ]


async def test_playback_takes_as_long_as_the_recording(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    # The gaps of a player at 144 fps. They don't divide by the step.
    gap, step = 0.104, 0.051
    frame_count = 500
    recording.frames[:] = [
        make_actor_data(round(idx * gap * 1000))
        for idx in range(frame_count)
    ]
    playback = PlaybackSession(connection, recording)
    await playback.play()

    # The time before the first frame doesn't count.
    await playback._on_frame_step(FrameStepEvent(3))
    send = connection.send_actor_stream_data
    assert send.await_count == 1

    # Each loop after the first one leaves out the first frame.
    expected = recording.frames + recording.frames[1:]
    elapsed = 0.0
    while send.await_count < len(expected):
        sent = send.await_count
        await playback._on_frame_step(FrameStepEvent(step))
        elapsed += step
        if send.await_count > sent:
            # Never early, and late by less than a step.
            assert 0 <= elapsed - sent * gap + 1e-6 < step + 2e-6

    assert elapsed == pytest.approx((len(expected) - 1) * gap, abs=step)
    assert send.await_args_list == [call(SID, frame) for frame in expected]


async def test_playback_does_not_count_paused_time(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    recording.frames[:] = [make_actor_data(time) for time in (0, 100, 200)]
    playback = PlaybackSession(connection, recording)
    await playback.play()
    send = connection.send_actor_stream_data

    await playback._on_frame_step(FrameStepEvent(0.0625))
    playback.pause()
    for _ in range(10):
        await playback._on_frame_step(FrameStepEvent(0.0625))
    playback.resume()

    for sent in (1, 2, 2, 3):
        await playback._on_frame_step(FrameStepEvent(0.0625))
        assert send.await_count == sent


async def test_playback_ignores_time_that_goes_backwards(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    frames = [make_actor_data(time) for time in (60_000, 0, 100, 200)]
    recording.frames[:] = frames
    playback = PlaybackSession(connection, recording)
    await playback.play()

    # The second frame is due at once, so it goes out on the next step. The
    # others are due 0.1 and 0.2 seconds after the first one.
    for sent in (1, 2, 3, 3, 4):
        await playback._on_frame_step(FrameStepEvent(0.0625))
        assert connection.send_actor_stream_data.await_args_list == [
            call(SID, frame) for frame in frames[:sent]
        ]


async def test_playback_waits_for_pending_send(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    playback = PlaybackSession(connection, recording)
    frames = [make_actor_data(time) for time in (0, 100, 200)]
    recording.frames[:] = frames
    await playback.play()

    can_send = asyncio.Event()

    async def send(*_: object) -> None:
        await can_send.wait()

    connection.send_actor_stream_data.side_effect = send

    # The connection runs each step as a task of its own.
    async with asyncio.TaskGroup() as tasks:
        for _ in range(5):
            tasks.create_task(playback._on_frame_step(FrameStepEvent(0.1)))
            await asyncio.sleep(0)
        assert connection.send_actor_stream_data.call_args_list == [
            call(SID, frames[0])
        ]
        assert playback.curr_frame == frames[1]
        can_send.set()

    # Both frames are overdue, but a step sends only one.
    for sent in (2, 3):
        await playback._on_frame_step(FrameStepEvent(0.0625))
        assert connection.send_actor_stream_data.call_args_list == [
            call(SID, frame) for frame in frames[:sent]
        ]


async def test_playback_goes_on_after_failed_send(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    playback = PlaybackSession(connection, recording)
    frames = [make_actor_data(time) for time in (0, 100)]
    recording.frames[:] = frames
    await playback.play()

    connection.send_actor_stream_data.side_effect = [ValueError('mine'), None]
    with pytest.raises(ValueError, match='mine'):
        await playback._on_frame_step(FrameStepEvent(0.1))
    await playback._on_frame_step(FrameStepEvent(0.1))

    assert connection.send_actor_stream_data.call_args_list == [
        call(SID, frame) for frame in frames
    ]


async def test_playback_does_not_validate_frames(
    recordings: Path,
    connection: Mock,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    recording.frames[:] = [make_actor_data(time) for time in (0, 100)]
    playback = PlaybackSession(connection, recording)
    await playback.play()

    validator = Mock()
    # Every way to build a validated model goes through this.
    monkeypatch.setattr(ActorStreamData, '__pydantic_validator__', validator)
    ActorStreamData.model_validate({})
    assert validator.mock_calls
    validator.reset_mock()

    for _ in range(3):
        await playback._on_frame_step(FrameStepEvent(0.1))

    assert connection.send_actor_stream_data.await_count == 3
    assert not validator.mock_calls


async def test_playback_leaves_recording_unchanged(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    recording.frames[:] = [make_actor_data(time) for time in (0, 100, 200)]
    before = recording.model_copy(deep=True)

    async def register(stream: ActorStreamRegister) -> int:
        stream.origin_source_id = UID + 1
        return SID

    async def send(_: int, frame: ActorStreamData) -> None:
        frame.time = 1_000_000

    connection.register_stream.side_effect = register
    connection.send_actor_stream_data.side_effect = send

    playback = PlaybackSession(connection, recording)
    await playback.play()
    # The second loop needs the recorded times too.
    for _ in range(6):
        await playback._on_frame_step(FrameStepEvent(0.1))

    assert connection.send_actor_stream_data.await_count == 6
    assert recording == before


def test_pauses_every_recording_of_a_user(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    recorder = StreamRecorder(connection, recordings)
    other_uid = UID + 1
    keys = [(UID, SID), (UID, SID + 1), (other_uid, SID)]
    for uid, sid in keys:
        add_stream(
            connection,
            source.user.model_copy(update={'unique_id': uid}),
            source.stream.model_copy(update={
                'origin_source_id': uid,
                'origin_stream_id': sid,
            })
        )
        recorder.start_recording(uid, sid)

    def active() -> list[tuple[int, int]]:
        return [
            key for key, session in recorder.recordings.items()
            if session.is_recording
        ]

    recorder.pause_recording(UID)
    assert active() == [(other_uid, SID)]
    recorder.resume_recording(UID, SID)
    assert active() == [(UID, SID), (other_uid, SID)]
    recorder.resume_recording(UID)
    assert active() == keys


async def test_failed_save_does_not_stop_the_end_of_a_session(
    recordings: Path,
    connection: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    add_stream(connection, source.user, source.stream)

    recorder = StreamRecorder(connection, recordings)
    recorder.start_recording(UID, SID)
    recorder.recordings[UID, SID].recording.frames.append(FRAME)
    monkeypatch.setattr(Recording, 'save', Mock(side_effect=OSError('full')))
    await recorder.end_session()

    assert recorder.recordings == {}
    assert recorder.last_recording == 'source.rec'
    assert 'Could not save recording' in caplog.text


async def test_end_of_a_session_after_a_failed_stop(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    recorder = StreamRecorder(connection, recordings)

    for sid in (SID, SID + 1):
        register = source.stream.model_copy(update={'origin_stream_id': sid})
        add_stream(connection, source.user, register)
        recorder.start_recording(UID, sid)
    with pytest.raises(StreamRecordingError, match='Nothing was recorded'):
        await recorder.stop_recording(UID, SID)

    recording = recorder.recordings[UID, SID + 1].recording
    recording.frames.append(FRAME)
    await recorder.end_session()
    await asyncio.sleep(0)

    # There is no connection to announce it on.
    connection.send_chat.assert_not_called()
    assert (recordings / recording.filename).is_file()
    assert recorder.recordings == {}
    assert not emitter.listeners('stream_data')


async def test_stop_without_frames_leaves_nothing_behind(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    add_stream(connection, source.user, source.stream)
    recorder = StreamRecorder(connection, recordings)

    recorder.start_recording(UID, SID)
    assert len(emitter.listeners('stream_data')) == 1
    with pytest.raises(StreamRecordingError, match='Nothing was recorded'):
        await recorder.stop_recording(UID, SID)

    assert recorder.recordings == {}
    assert not emitter.listeners('stream_data')
    assert [path.name for path in recordings.iterdir()] == ['source.rec']
    assert recorder.last_recording == 'source.rec'

    # The same stream can be recorded again.
    recorder.start_recording(UID, SID)
    recorder.recordings[UID, SID].recording.frames.append(FRAME)
    await recorder.stop_recording(UID, SID)
    assert not emitter.listeners('stream_data')


@pytest.mark.parametrize('name', ['lap', 'lap.rec'])
async def test_records_to_custom_filename(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    name: str
) -> None:
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID), (UID, SID + 1))
    await recorder.end_session()

    recorder.start_recording(UID, SID, name)
    # A name that only differs in case is the same file on Windows.
    with pytest.raises(FilenameTakenError):
        recorder.start_recording(UID, SID + 1, 'LAP')
    emit_frame(connection, emitter, UID, SID)
    assert await recorder.stop_recording(UID, SID) == 'lap.rec'
    saved = (recordings / 'lap.rec').read_bytes()

    with pytest.raises(FilenameTakenError):
        recorder.start_recording(UID, SID, name)
    assert recorder.recordings == {}
    assert not emitter.listeners('stream_data')
    assert (recordings / 'lap.rec').read_bytes() == saved

    playback = await recorder.play_recording('lap')
    assert playback.recording.filename == Path('lap.rec')


@pytest.mark.parametrize('name', REJECTED_NAMES, ids=ascii)
async def test_refuses_to_record_to_name(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    name: str
) -> None:
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID))
    await recorder.end_session()

    with pytest.raises(InvalidFilenameError):
        recorder.start_recording(UID, SID, name)

    assert recorder.recordings == {}
    assert not emitter.listeners('stream_data')


@pytest.mark.parametrize('is_stopped', [True, False])
@pytest.mark.parametrize('is_file', [True, False])
async def test_falls_back_to_default_filename(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    is_file: bool,
    is_stopped: bool
) -> None:
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID))
    await recorder.end_session()
    recorder.start_recording(UID, SID, 'lap')
    emit_frame(connection, emitter, UID, SID)
    if is_file:
        (recordings / 'lap.rec').write_text('other')
    else:
        # No file can have this name, as with a path that is too long.
        session = recorder.recordings[UID, SID]
        session.recording.filename = Path('missing', 'lap.rec')

    if is_stopped:
        await recorder.stop_recording(UID, SID)
    else:
        await recorder.end_session()

    name = recorder.last_recording
    assert name is not None
    assert name.startswith('0001-10-')
    assert Recording.load(recordings, name).frames == [FRAME]
    if is_file:
        assert (recordings / 'lap.rec').read_text() == 'other'


def test_failed_write_leaves_no_file(
    recordings: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    def open_full(path: Path, mode: str) -> Mock:
        path.open(mode).close()
        file = MagicMock()
        file.__enter__.return_value = file
        file.__exit__.return_value = None
        file.write.side_effect = OSError('No space left on device')
        return file

    monkeypatch.setattr(stream_recorder, 'open', open_full, raising=False)
    with pytest.raises(OSError, match='No space left'):
        save_recording(recordings / 'lap.rec')

    assert list(recordings.iterdir()) == []


async def test_splits_announcement_with_long_filename(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    name = 'x' * 80 + '.rec'
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID))
    await recorder.end_session()
    recorder.start_recording(UID, SID, name)
    emit_frame(connection, emitter, UID, SID)

    emitter.emit('user_leave', UserLeaveEvent(UID, connection.users[UID]))
    await emitter.wait_for_complete()

    assert connection.send_chat.await_args_list == [
        call('Stopped recording uid=1 sid=10 (player left), saved as'),
        call(f'| {name}'),
    ]


async def test_refuses_second_recording_of_a_stream(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load(recordings, 'source.rec')
    add_stream(connection, source.user, source.stream)
    recorder = StreamRecorder(connection, recordings)

    recorder.start_recording(UID, SID)
    session = recorder.recordings[UID, SID]
    with pytest.raises(StreamRecordingError, match='already being recorded'):
        recorder.start_recording(UID, SID)

    assert recorder.recordings == {(UID, SID): session}
    assert session.is_recording
    assert len(emitter.listeners('stream_data')) == 1


@pytest.mark.parametrize('loop', [False, True])
@pytest.mark.parametrize('frame_count', [1, 3])
async def test_plays_once_or_in_a_loop(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    frame_count: int,
    loop: bool
) -> None:
    save_recording(recordings / 'source.rec')
    recorder = StreamRecorder(connection, recordings)
    playback = await recorder.play_recording('source.rec', loop=loop)
    playback.recording.frames[:] = [
        make_actor_data(time * 50) for time in range(frame_count)
    ]
    sent = connection.send_actor_stream_data

    async def step() -> None:
        emitter.emit('frame_step', FrameStepEvent(0.0625))
        await emitter.wait_for_complete()

    for _ in range(frame_count):
        await step()
    assert sent.await_count == frame_count
    connection.unregister_stream.assert_not_awaited()

    for _ in range(3):
        await step()
    if loop:
        assert sent.await_count == frame_count + 3
        assert recorder.playlist == [playback]
        connection.unregister_stream.assert_not_awaited()
    else:
        assert sent.await_count == frame_count
        assert recorder.playlist == []
        assert playback.status is PlaybackStatus.STOPPED
        assert not emitter.listeners('frame_step')
        connection.unregister_stream.assert_awaited_once_with(SID)


async def test_playback_ends_after_failed_send(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    connection.send_actor_stream_data.side_effect = ConnectionError
    recorder = StreamRecorder(connection, recordings)
    playback = await recorder.play_recording('source.rec')

    with pytest.raises(ConnectionError):
        await playback._on_frame_step(FrameStepEvent(0.05))
    await playback._on_frame_step(FrameStepEvent(0.05))

    assert recorder.playlist == []
    connection.unregister_stream.assert_awaited_once_with(SID)


async def test_refuses_to_control_unknown_playback(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recorder = StreamRecorder(connection, recordings)
    playback = await recorder.play_recording('source.rec')

    with pytest.raises(StreamRecordingError):
        recorder.pause_playback(SID + 1)
    with pytest.raises(StreamRecordingError):
        recorder.resume_playback(SID + 1)
    with pytest.raises(StreamRecordingError):
        await recorder.stop_playback(SID + 1)

    assert recorder.playlist == [playback]
    assert playback.status is PlaybackStatus.PLAYING


async def test_stops_every_playback(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    save_recording(recordings / 'source.rec')
    sids = [SID, SID + 1, SID + 2]
    connection.register_stream.side_effect = sids
    recorder = StreamRecorder(connection, recordings)
    for _ in sids:
        await recorder.play_recording('source.rec')
    playbacks = recorder.playlist.copy()
    assert len(emitter.listeners('frame_step')) == 3

    await recorder.stop_playback()

    assert connection.unregister_stream.await_args_list == [
        call(sid) for sid in sids
    ]
    assert recorder.playlist == []
    assert not emitter.listeners('frame_step')
    for playback in playbacks:
        assert playback.status is PlaybackStatus.STOPPED


@pytest.mark.parametrize('drops', [False, True])
async def test_stops_each_playback_once(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    drops: bool
) -> None:
    save_recording(recordings / 'source.rec')
    connection.register_stream.side_effect = [SID, SID + 1]
    recorder = StreamRecorder(connection, recordings)
    for _ in range(2):
        await recorder.play_recording('source.rec')

    async def unregister(sid: int) -> None:
        # Something else stops the playbacks while this one is sending.
        if sid == SID:
            if drops:
                await recorder.end_session()
            else:
                await recorder.stop_playback()

    connection.unregister_stream.side_effect = unregister
    await recorder.stop_playback()

    # The ids mean nothing after a drop.
    sids = [SID] if drops else [SID, SID + 1]
    assert connection.unregister_stream.await_args_list == [
        call(sid) for sid in sids
    ]
    assert recorder.playlist == []
    assert not emitter.listeners('frame_step')


async def test_failed_unregister_leaves_no_listener(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    save_recording(recordings / 'source.rec')
    connection.unregister_stream.side_effect = ConnectionError
    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording('source.rec')

    with pytest.raises(ConnectionError):
        await recorder.stop_playback(SID)

    assert recorder.playlist == []
    assert not emitter.listeners('frame_step')


async def test_end_of_a_session_stops_playbacks(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    save_recording(recordings / 'source.rec')
    recorder = StreamRecorder(connection, recordings)
    await recorder.play_recording('source.rec')
    [playback] = recorder.playlist

    await recorder.end_session()

    assert playback.status is PlaybackStatus.STOPPED
    assert recorder.playlist == []
    assert not emitter.listeners('frame_step')
    connection.unregister_stream.assert_not_called()


async def test_plays_recording_with_one_frame(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    recording = Recording.load(recordings, 'source.rec')
    assert recording.frames == [FRAME]
    playback = PlaybackSession(connection, recording)
    await playback.play()

    for _ in range(3):
        await playback._on_frame_step(FrameStepEvent(0.05))

    assert connection.send_actor_stream_data.await_args_list == [
        call(SID, FRAME)
    ] * 3


def start_recordings(
    recorder: StreamRecorder,
    *keys: tuple[int, int]
) -> None:
    """Start recording a vehicle for each user id and stream id"""
    data = RECORDING_0_1_0['recording']
    assert isinstance(data, dict)
    for uid, sid in keys:
        add_stream(
            cast(Mock, recorder.server),
            UserInfo(**data['user'] | {'unique_id': uid}),
            ActorStreamRegister(**data['stream'] | {
                'origin_source_id': uid,
                'origin_stream_id': sid,
            })
        )
        recorder.start_recording(uid, sid)


def emit_frame(
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    uid: int,
    sid: int,
    time: int = 0
) -> None:
    """Let the connection receive a frame of a vehicle"""
    emitter.emit('stream_data', StreamDataEvent(
        uid,
        connection.users[uid].get_stream(sid),
        make_actor_data(time)
    ))


async def test_saves_recordings_of_a_user_who_leaves(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    other = (UID + 1, SID)
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID), (UID, SID + 1), other)
    # A paused recording is saved too.
    emit_frame(connection, emitter, UID, SID)
    recorder.pause_recording(UID, SID)
    emit_frame(connection, emitter, UID, SID + 1)
    names = [
        recorder.recordings[UID, sid].recording.filename.name
        for sid in (SID, SID + 1)
    ]

    emitter.emit('user_leave', UserLeaveEvent(UID, connection.users[UID]))

    # They stop before anything else can happen.
    assert list(recorder.recordings) == [other]
    assert len(emitter.listeners('stream_data')) == 1

    await emitter.wait_for_complete()
    assert {path.name for path in recordings.iterdir()} == set(names)
    assert recorder.last_recording == names[1]
    for name in names:
        assert len(Recording.load(recordings, name).frames) == 1
    assert connection.send_chat.await_args_list == [
        call(
            f'Stopped recording uid=1 sid={sid} (player left), '
            f'saved as {name}'
        )
        for sid, name in zip((SID, SID + 1), names, strict=True)
    ]


async def test_saves_recording_of_a_removed_vehicle(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    others = [(UID, SID + 1), (UID + 1, SID)]
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID), *others)
    emit_frame(connection, emitter, UID, SID)
    name = recorder.recordings[UID, SID].recording.filename.name

    emitter.emit('stream_unregister', StreamUnregisterEvent(UID, SID))
    # Nothing records this one any more.
    emitter.emit('stream_unregister', StreamUnregisterEvent(UID, SID))
    await emitter.wait_for_complete()

    assert [path.name for path in recordings.iterdir()] == [name]
    assert list(recorder.recordings) == others
    assert len(emitter.listeners('stream_data')) == 2
    connection.send_chat.assert_awaited_once_with(
        f'Stopped recording uid=1 sid=10 (vehicle removed), saved as {name}'
    )


async def test_saves_recording_that_is_full(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_recorder, 'MAX_RECORDING_FRAMES', 3)
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID))
    name = recorder.recordings[UID, SID].recording.filename.name

    for time in range(2):
        emit_frame(connection, emitter, UID, SID, time)
    assert list(recorder.recordings) == [(UID, SID)]
    for time in range(2, 5):
        emit_frame(connection, emitter, UID, SID, time)
    await emitter.wait_for_complete()

    frames = Recording.load(recordings, name).frames
    assert [frame.time for frame in frames] == [0, 1, 2]
    assert recorder.recordings == {}
    assert not emitter.listeners('stream_data')
    connection.send_chat.assert_awaited_once_with(
        'Stopped recording uid=1 sid=10 (limit reached), '
        f'saved as {name}'
    )


@pytest.mark.parametrize('has_frame', [False, True])
async def test_user_leaves_without_a_saved_recording(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    caplog: pytest.LogCaptureFixture,
    has_frame: bool
) -> None:
    recorder = StreamRecorder(connection, recordings)
    # A file can't be saved in a folder that is gone.
    recordings.rmdir()
    start_recordings(recorder, (UID, SID))
    if has_frame:
        emit_frame(connection, emitter, UID, SID)

    emitter.emit('user_leave', UserLeaveEvent(UID, connection.users[UID]))
    await emitter.wait_for_complete()

    assert recorder.recordings == {}
    assert recorder.last_recording is None
    assert not emitter.listeners('stream_data')
    assert ('Could not save recording' in caplog.text) is has_frame
    assert '[EVENT] error' not in caplog.text
    result = (
        'but it could not be saved' if has_frame else 'nothing was recorded'
    )
    connection.send_chat.assert_awaited_once_with(
        f'Stopped recording uid=1 sid=10 (player left), {result}'
    )


@pytest.fixture
def held_save(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Hold every save until the event is set"""
    event = threading.Event()
    save = Recording.save

    def wait_and_save(recording: Recording, folder: Path) -> None:
        # On the event loop, nothing could set it.
        assert event.wait(5), 'The save held up the event loop'
        save(recording, folder)

    monkeypatch.setattr(Recording, 'save', wait_and_save)
    yield event
    event.set()


async def test_recorder_stays_usable_while_saving(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    held_save: threading.Event
) -> None:
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID + 1))
    add_stream(
        connection,
        connection.users[UID].info,
        recorder.recordings[UID, SID + 1].recording.stream.model_copy(
            update={'origin_stream_id': SID}
        )
    )
    recorder.start_recording(UID, SID, 'first')
    emit_frame(connection, emitter, UID, SID, 1)
    emit_frame(connection, emitter, UID, SID + 1, 2)

    first = asyncio.create_task(recorder.stop_recording(UID, SID))
    await asyncio.sleep(0)
    with pytest.raises(StreamRecordingError, match='is not being recorded'):
        await recorder.stop_recording(UID, SID)
    with pytest.raises(FilenameTakenError):
        recorder.start_recording(UID, SID, 'FIRST')
    # The stream can be recorded again, with another name.
    recorder.start_recording(UID, SID, 'second')
    emit_frame(connection, emitter, UID, SID, 3)
    second = asyncio.create_task(recorder.stop_recording(UID, SID))
    await asyncio.sleep(0)
    # This waits for both, and so plays the latest one.
    playback = asyncio.create_task(recorder.play_recording(None))
    await asyncio.sleep(0)
    assert list(recordings.iterdir()) == []

    held_save.set()
    assert await first == 'first.rec'
    assert await second == 'second.rec'
    assert (await playback).recording.frames == [make_actor_data(3)]
    assert recorder.last_recording == 'second.rec'
    assert list(recorder.recordings) == [(UID, SID + 1)]
    assert Recording.load(recordings, 'first').frames == [make_actor_data(1)]

    # A name is free again once its file is gone.
    (recordings / 'first.rec').unlink()
    recorder.start_recording(UID, SID, 'first')


async def test_name_of_empty_recording_is_free(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter
) -> None:
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID))
    await recorder.end_session()

    recorder.start_recording(UID, SID, 'lap')
    with pytest.raises(StreamRecordingError, match='Nothing was recorded'):
        await recorder.stop_recording(UID, SID)
    recorder.start_recording(UID, SID, 'lap')
    emitter.emit('stream_unregister', StreamUnregisterEvent(UID, SID))
    recorder.start_recording(UID, SID, 'lap')


@pytest.mark.parametrize('is_command', [True, False])
async def test_save_goes_on_after_cancellation(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    held_save: threading.Event,
    is_command: bool
) -> None:
    recorder = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID), (UID + 1, SID))
    recording = recorder.recordings[UID, SID].recording
    emit_frame(connection, emitter, UID, SID)

    if is_command:
        task = asyncio.create_task(recorder.stop_recording(UID, SID))
        await asyncio.sleep(0)
        task.cancel()
    else:
        # Fill the worker, so that the next save has to wait in line.
        emit_frame(connection, emitter, UID + 1, SID)
        user = connection.users[UID + 1]
        emitter.emit('user_leave', UserLeaveEvent(UID + 1, user))
        emitter.emit('user_leave', UserLeaveEvent(UID, connection.users[UID]))
        await asyncio.sleep(0)
        # This is what the end of the connection does.
        for listener in emitter._waiting:
            listener.cancel()
    await emitter.wait_for_complete()

    end = asyncio.create_task(recorder.end_session())
    await asyncio.sleep(0)
    assert not end.done()
    held_save.set()
    await end

    # The end of the session waited for the file.
    assert (recordings / recording.filename).is_file()
    assert recorder.last_recording == recording.filename.name
    connection.send_chat.assert_not_called()


async def test_other_client_waits_for_a_save(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    held_save: threading.Event
) -> None:
    recorder = StreamRecorder(connection, recordings)
    other = StreamRecorder(connection, recordings)
    start_recordings(recorder, (UID, SID))
    name = recorder.recordings[UID, SID].recording.filename.name
    emit_frame(connection, emitter, UID, SID)

    stop = asyncio.create_task(recorder.stop_recording(UID, SID))
    await asyncio.sleep(0)
    playback = asyncio.create_task(other.play_recording(name))
    # Without the wait, this is enough to find that there is no file.
    await asyncio.sleep(0.1)
    assert not playback.done()
    held_save.set()

    await stop
    assert (await playback).recording.frames == [make_actor_data(0)]


def test_saves_in_small_pieces(
    recordings: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes: list[int] = []

    def open_spy(path: Path, mode: str) -> MagicMock:
        file = MagicMock()
        file.__enter__.return_value.write.side_effect = (
            lambda data: sizes.append(len(data))
        )
        file.__exit__.return_value = None
        return file

    save_recording(recordings / 'lap.rec')
    recording = Recording.load(recordings, 'lap.rec')
    recording.frames = [FRAME] * 1000
    monkeypatch.setattr(stream_recorder, 'open', open_spy, raising=False)
    recording.save(recordings)

    # Encoding all of it at once would block the event loop.
    frame_size = len(FRAME.pack().hex())
    assert sum(sizes) > 1000 * frame_size
    assert max(sizes) < 2 * frame_size


async def test_uses_files_outside_of_the_event_loop(
    recordings: Path,
    connection: Mock,
    emitter: AsyncIOEventEmitter,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, bool]] = []
    save, load = Recording.save, Recording.load

    def is_outside() -> bool:
        return threading.current_thread() is not threading.main_thread()

    def spy_save(recording: Recording, folder: Path) -> None:
        calls.append(('save', is_outside()))
        save(recording, folder)

    def spy_load(folder: Path, filename: str) -> Recording:
        calls.append(('load', is_outside()))
        return load(folder, filename)

    monkeypatch.setattr(Recording, 'save', spy_save)
    monkeypatch.setattr(Recording, 'load', spy_load)
    monkeypatch.setattr(stream_recorder, 'MAX_RECORDING_FRAMES', 2)
    recorder = StreamRecorder(connection, recordings)
    keys = [(UID + 1, SID), *((UID, SID + index) for index in range(4))]
    start_recordings(recorder, *keys)
    for uid, sid in keys:
        emit_frame(connection, emitter, uid, sid)

    await recorder.stop_recording(UID, SID)
    emit_frame(connection, emitter, UID, SID + 1)  # full
    emitter.emit('stream_unregister', StreamUnregisterEvent(UID, SID + 2))
    user = connection.users[UID + 1]
    emitter.emit('user_leave', UserLeaveEvent(UID + 1, user))
    await emitter.wait_for_complete()
    await recorder.end_session()
    await recorder.play_recording(None)

    assert calls == [('save', True)] * 5 + [('load', True)]
