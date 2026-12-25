import json
import os
import traceback
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import RoRClient, stream_recorder
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    AuthStatus,
    StreamType,
)
from ror_server_bot.ror_bot.models import (
    ActorStreamData,
    ActorStreamRegister,
    ChatStreamRegister,
    UserInfo,
)
from ror_server_bot.ror_bot.ror_connection import RoRConnection
from ror_server_bot.ror_bot.stream_recorder import (
    PlaybackStatus,
    Recording,
    StreamRecorder,
    StreamRecordingError,
)
from ror_server_bot.ror_bot.user import Stream

UID = 1
SID = 10

TOKEN = 'FAKE-TOKEN'  # noqa: S105
PASSWORD = 'FAKE-PASSWORD'  # noqa: S105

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
        'frames': [b'frame'.hex()],
    },
}
"""A file as the code before format version 0.2.0 wrote it"""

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
]


@pytest.fixture
def recordings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty recordings folder"""
    folder = tmp_path / 'recordings'
    folder.mkdir()
    monkeypatch.setattr(stream_recorder, 'RECORDINGS_PATH', folder)
    return folder


@pytest.fixture
def connection() -> Mock:
    """A connection that registers every stream"""
    connection = Mock(spec=RoRConnection)
    connection.register_stream.return_value = SID
    return connection


def save_recording(path: Path) -> None:
    """Save a recording that can be loaded and played to any path"""
    Recording(
        server=Mock(spec=RoRConnection),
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
        frames=[b'frame'],
        filename=path,
    ).save()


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
            if name.isprintable() and '/' not in name and name.strip('.'):
                save_recording(folder / name)


async def assert_rejected(name: str, connection: Mock) -> None:
    """Check that neither way to load a recording accepts the name"""
    with pytest.raises(StreamRecordingError, match='INVALID_FILENAME'):
        Recording.load(name, connection)

    recorder = StreamRecorder(connection)
    with pytest.raises(StreamRecordingError):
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

    recorder = StreamRecorder(connection)
    await recorder.play_recording(name)

    [recording] = recorder.playlist
    assert recording.playback is PlaybackStatus.PLAYING
    assert recording.frames == [b'frame']


@pytest.mark.parametrize('name', REJECTED_NAMES, ids=ascii)
async def test_rejects_name(
    recordings: Path,
    connection: Mock,
    name: str
) -> None:
    plant_recordings(recordings)

    await assert_rejected(name, connection)


async def test_rejects_absolute_path(
    recordings: Path,
    connection: Mock
) -> None:
    plant_recordings(recordings)

    await assert_rejected(str(recordings.parent / 'x.rec'), connection)
    await assert_rejected(str(recordings / 'plain.rec'), connection)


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

    await assert_rejected('link.rec', connection)


async def test_missing_recording(recordings: Path, connection: Mock) -> None:
    with pytest.raises(StreamRecordingError, match='NO_RECORDING_FOUND'):
        await StreamRecorder(connection).play_recording('missing.rec')


async def test_plays_latest_recording_after_restart(
    recordings: Path,
    connection: Mock
) -> None:
    for name, modified in ('old.rec', 1), ('new.rec', 3), ('mid.rec', 2):
        save_recording(recordings / name)
        os.utime(recordings / name, (modified, modified))

    recorder = StreamRecorder(connection)
    await recorder.play_recording(None)

    assert recorder.last_recording == 'new.rec'
    assert len(recorder.playlist) == 1


async def test_plays_recording_that_just_stopped(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load('source.rec', connection)
    connection.get_stream.return_value = Stream(source.stream)

    recorder = StreamRecorder(connection)
    recorder.start_recording(source.user, SID)
    recorder.recordings[UID][SID].frames.append(b'new frame')
    name = recorder.stop_recording(UID, SID)
    await recorder.play_recording(None)

    assert (recordings / name).is_file()
    assert recorder.last_recording == name
    assert recorder.playlist[0].frames == [b'new frame']


def test_saved_file_has_no_secrets(
    recordings: Path,
    connection: Mock
) -> None:
    save_old_recording(recordings / 'old.rec')
    source = Recording.load('old.rec', connection)
    connection.get_stream.return_value = Stream(source.stream)

    recorder = StreamRecorder(connection)
    recorder.start_recording(source.user, SID)
    recorder.recordings[UID][SID].frames.append(b'frame')
    name = recorder.stop_recording(UID, SID)

    # An old recording that is saved again
    source.filename = Path('again.rec')
    source.save()

    for saved in name, 'again.rec':
        contents = (recordings / saved).read_text()
        assert TOKEN not in contents
        assert PASSWORD not in contents
    # The user in the session keeps them.
    assert source.user.user_token == TOKEN
    assert source.user.server_password == PASSWORD

    loaded = Recording.load(name, connection)
    assert loaded.stream == source.stream
    assert loaded.frames == [b'frame']


async def test_plays_old_recording(recordings: Path, connection: Mock) -> None:
    path = recordings / 'old.rec'
    save_old_recording(path)
    contents = path.read_bytes()

    recorder = StreamRecorder(connection)
    await recorder.play_recording('old.rec')

    assert recorder.playlist[0].frames == [b'frame']
    assert path.read_bytes() == contents


def test_loads_previous_format_version(
    recordings: Path,
    connection: Mock
) -> None:
    (recordings / 'old.rec').write_text(json.dumps(RECORDING_0_1_0))

    recording = Recording.load('old.rec', connection)
    assert recording.user.username == 'user'
    assert recording.stream.name == 'truck.truck'
    assert recording.frames == [b'frame']


def test_saves_current_format_version(recordings: Path) -> None:
    path = recordings / 'new.rec'
    save_recording(path)
    assert json.loads(path.read_bytes())['version'] == '0.2.0'


@pytest.mark.parametrize('version', ['0.0.9', '0.3.0', None, ['0.1.0']])
def test_rejects_other_format_version(
    recordings: Path,
    connection: Mock,
    version: object
) -> None:
    path = recordings / 'other.rec'
    save_recording(path)
    data = json.loads(path.read_bytes())
    path.write_text(json.dumps(data | {'version': version}))

    with pytest.raises(StreamRecordingError, match='VERSION_MISMATCH'):
        Recording.load('other.rec', connection)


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

    recorder = StreamRecorder(connection)
    await recorder.play_recording('old.rec')
    [recording] = recorder.playlist
    connection.register_stream.assert_awaited_once_with(recording.stream)
    await recording._on_frame_step(0.1)
    connection.send_actor_stream_data.assert_awaited_once_with(SID, frame)

    recording.save()
    stream = json.loads(path.read_bytes())['recording']['stream']
    assert stream == recording.stream.model_dump(mode='json')
    assert not {'actor_type', 'position', 'rotation'} & stream.keys()


def test_records_only_the_vehicle(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load('source.rec', connection)
    other = source.stream.model_copy(update={'origin_stream_id': SID + 1})
    chat = ChatStreamRegister(
        type=StreamType.CHAT,
        status=0,
        origin_source_id=UID,
        origin_stream_id=SID,
        name='chat',
        reg_data='',
    )
    data = ActorStreamData.from_bytes(bytes(ActorStreamData.calc_size()))
    connection.get_stream.return_value = Stream(source.stream)

    recorder = StreamRecorder(connection)
    recorder.start_recording(source.user, SID)
    recording = recorder.recordings[UID][SID]
    recording._on_stream_data(UID, Stream(source.stream), data)
    recording._on_stream_data(UID, Stream(other), data)
    recording._on_stream_data(UID, Stream(chat), data)
    recording._on_stream_data(UID + 1, Stream(source.stream), data)
    assert recording.frames == [data.pack()]

    connection.get_stream.return_value = Stream(chat)
    with pytest.raises(StreamRecordingError, match='only record actor'):
        recorder.start_recording(source.user, SID)


def test_stops_recording_of_current_stream(
    recordings: Path,
    connection: Mock
) -> None:
    save_recording(recordings / 'source.rec')
    source = Recording.load('source.rec', connection)
    connection.get_stream.return_value = Stream(source.stream)
    connection.get_current_stream.return_value = Stream(source.stream)

    recorder = StreamRecorder(connection)
    recorder.start_recording(source.user, SID)
    recorder.recordings[UID][SID].frames.append(b'frame')
    recorder.stop_recording(UID)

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
    connection: Mock,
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

    with pytest.raises((StreamRecordingError, ValueError)) as error:
        Recording.load('old.rec', connection)

    text = ''.join(traceback.format_exception(error.value))
    text += repr(error.value)
    assert 'FAKE' not in text


@pytest.mark.parametrize(('name', 'plays'), [
    ('plain.rec', True),
    ('./plain.rec', False),
    ('plain.rec/', False),
    ('../x.rec', False),
])
async def test_play_command(
    recordings: Path,
    connection: Mock,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    plays: bool
) -> None:
    plant_recordings(recordings)
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig.model_construct(host='127.0.0.1', port=12000),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix='>',
    ))
    connection.get_user.return_value.auth_status = AuthStatus.MOD
    client.server = connection
    client.stream_recorder = StreamRecorder(connection)

    await client._on_chat(UID, f'>playback play {name}')

    assert bool(client.stream_recorder.playlist) is plays
