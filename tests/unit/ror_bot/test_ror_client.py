import math
from pathlib import Path
from unittest.mock import AsyncMock, call, Mock

import pytest

from ror_server_bot import __version__
from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import dispatcher, RoRClient, stream_recorder
from ror_server_bot.ror_bot.enums import AuthStatus, Color, RoRClientEvents
from ror_server_bot.ror_bot.models import UserInfo, Vector3
from ror_server_bot.ror_bot.ror_client import SAY_MAX_BYTES

UID = 8
NO_PERMISSION = 'You do not have permission to do that'
EVERYONE = (
    'help, prefix, ping, brb, afk, back, gtg, version, countdown, movebot, '
    'rotatebot, getpos, getrot'
)
STAFF = 'record, playback, recordings'
HELP_HINT = 'Use >help <command> for more info'
RECORD_USAGE = 'Usage: >record <start|stop|pause|resume> [sid]'
PLAYBACK_USAGE = (
    'Usage: >playback <play [filename]|stop [sid]|pause [sid]|resume [sid]>'
)
POSITION = f'Your position is: {Vector3(x=1, y=2, z=3):.2f}'
MOVEBOT_HELP = (
    'Moves the bot to a different position on the map.\n'
    'Usage: >movebot <x> <y> <z>'
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RoRClient:
    """A client that isn't connected and records what it sends"""
    monkeypatch.setattr(dispatcher, 'REPLY_DELAY_SEC', 0)
    monkeypatch.setattr(stream_recorder, 'RECORDINGS_PATH', tmp_path)
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1', port=12000),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix='>',
    ))
    monkeypatch.setattr(client.server, 'send_chat', AsyncMock())
    monkeypatch.setattr(client.server, 'move_bot', AsyncMock())
    monkeypatch.setattr(client.server, 'rotate_bot', AsyncMock())
    return client


def add_player(client: RoRClient, auth: AuthStatus) -> str:
    """Add the player, and return the name as it is in chat"""
    client.server.add_user(UserInfo(
        unique_id=UID,
        auth_status=auth,
        username='player',
        user_token='',
        server_password='',
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    ))
    return client.server.get_username_colored(UID)


@pytest.mark.parametrize(('line', 'auth', 'reply'), [
    ('>help', 'NONE', f'Available commands: {EVERYONE}\n{HELP_HINT}'),
    ('>help', 'MOD', f'Available commands: {EVERYONE}, {STAFF}\n{HELP_HINT}'),
    ('>help movebot', 'NONE', MOVEBOT_HELP),
    ('>help nope', 'NONE', 'Invalid command: nope'),
    ('>help a b', 'NONE', 'Usage: >help [command]'),
    ('>prefix', 'NONE', 'The prefix for commands is: >'),
    ('>prefix x', 'NONE', 'Usage: >prefix'),
    ('>ping', 'NONE', 'pong'),
    ('>ping x', 'NONE', 'Usage: >ping'),
    ('>brb', 'NONE', '{player} will brb!'),
    ('>afk', 'NONE', '{player} is afk'),
    ('>back', 'NONE', '{player} is back'),
    ('>gtg', 'NONE', '{player} is gtg'),
    ('>gtg x', 'NONE', 'Usage: >gtg'),
    ('>version', 'NONE', f'RoR Server Bot v{__version__}'),
    ('>version x', 'NONE', 'Usage: >version'),
    ('>countdown 3', 'NONE', '{player} started a 3 second countdown!'),
    ('>countdown 0', 'NONE', 'The countdown must be at least 1 second'),
    ('>countdown', 'NONE', 'Usage: >countdown <seconds>'),
    ('>countdown x', 'NONE', 'Usage: >countdown <seconds>'),
    ('>movebot 1 2', 'NONE', 'Usage: >movebot <x> <y> <z>'),
    ('>movebot 1 2 x', 'NONE', 'Usage: >movebot <x> <y> <z>'),
    ('>rotatebot 90', 'NONE', 'Rotated bot to 90.0'),
    ('>rotatebot x', 'NONE', 'Usage: >rotatebot <rotation>'),
    ('>getpos x', 'NONE', 'Usage: >getpos'),
    ('>getrot x', 'NONE', 'Usage: >getrot'),
    ('>record start', 'NONE', NO_PERMISSION),
    ('>record', 'MOD', RECORD_USAGE),
    ('>record x', 'MOD', RECORD_USAGE),
    ('>record play', 'MOD', RECORD_USAGE),
    ('>record stop', 'MOD', 'ERROR-NO_RECORDINGS_FOR_USER-8'),
    ('>record stop x', 'MOD', RECORD_USAGE),
    ('>record start 99', 'MOD', 'Something went wrong with >record'),
    ('>playback play', 'NONE', NO_PERMISSION),
    ('>playback play', 'ADMIN', 'ERROR-NO_RECORDING_FOUND'),
    ('>playback x', 'MOD', PLAYBACK_USAGE),
    ('>playback start', 'MOD', PLAYBACK_USAGE),
    ('>playback stop x', 'MOD', PLAYBACK_USAGE),
    ('>recordings', 'NONE', NO_PERMISSION),
    ('>recordings', 'MOD', 'No recordings available'),
    ('>recordings x', 'MOD', 'Usage: >recordings'),
])
async def test_commands(
    client: RoRClient,
    line: str,
    auth: str,
    reply: str
) -> None:
    player = add_player(client, AuthStatus[auth])

    await client._on_chat(UID, line)

    send_chat = client.server.send_chat
    assert isinstance(send_chat, AsyncMock)
    send_chat.assert_awaited_once_with(reply.replace('{player}', player))


async def test_help_shows_the_configured_prefix(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatcher, 'REPLY_DELAY_SEC', 0)
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1', port=12000),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix='bot:',
    ))
    send_chat = AsyncMock()
    monkeypatch.setattr(client.server, 'send_chat', send_chat)
    add_player(client, AuthStatus.MOD)

    await client._on_chat(UID, 'bot:help')
    await client._on_chat(UID, 'bot:help ping')

    (commands,), (ping,) = (call.args for call in send_chat.await_args_list)
    assert commands.endswith('\nUse bot:help <command> for more info')
    assert ping == 'Pings the bot.\nUsage: bot:ping'


async def test_movebot(client: RoRClient) -> None:
    add_player(client, AuthStatus.NONE)

    await client._on_chat(UID, '>movebot 1 2.5 3')

    assert isinstance(client.server.move_bot, AsyncMock)
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.move_bot.assert_awaited_once_with(Vector3(x=1, y=2.5, z=3))
    client.server.send_chat.assert_awaited_once_with(
        f'Moved bot to {Vector3(x=1, y=2.5, z=3)}'
    )


async def test_rotatebot(client: RoRClient) -> None:
    add_player(client, AuthStatus.NONE)

    await client._on_chat(UID, '>rotatebot 90')

    assert isinstance(client.server.rotate_bot, AsyncMock)
    client.server.rotate_bot.assert_awaited_once_with(math.radians(90))


@pytest.mark.parametrize(('command', 'value', 'reply'), [
    ('getpos', Vector3(x=1, y=2, z=3), POSITION),
    ('getpos', None, 'Could not get your position'),
    ('getrot', None, 'Could not get your rotation'),
    ('getrot', 0, 'Your rotation is: 0.00'),
    ('getrot', math.pi / 2, 'Your rotation is: 90.00'),
])
async def test_player_position(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    value: Vector3 | float | None,
    reply: str
) -> None:
    add_player(client, AuthStatus.NONE)
    get_value = Mock(return_value=value)
    monkeypatch.setattr(client.server, 'get_position', get_value)
    monkeypatch.setattr(client.server, 'get_rotation', get_value)

    await client._on_chat(UID, f'>{command}')

    get_value.assert_called_once_with(UID)
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)


async def test_countdown(client: RoRClient) -> None:
    player = add_player(client, AuthStatus.NONE)

    await client._on_chat(UID, '>countdown 2')
    assert isinstance(client.server.send_chat, AsyncMock)
    # It sends one message a second, and stops after the last one.
    for sent in (2, 2, 3, 3, 4, 4, 4):
        client.server._emit(RoRClientEvents.FRAME_STEP, 0.5)
        await client.server._event_emitter.wait_for_complete()
        assert client.server.send_chat.await_count == sent

    assert client.server.send_chat.await_args_list == [
        call(f'{player} started a 2 second countdown!'),
        call(f'{Color.RED}\t2'),
        call(f'{Color.RED}\t1'),
        call(f'{Color.GREEN}\tGO!!!'),
    ]


@pytest.mark.parametrize(('args', 'sid', 'action'), [
    ('start', 12, 'Started'),
    ('start 5', 5, 'Started'),
    ('stop', 12, 'Stopped'),
    ('pause 5', 5, 'Paused'),
    ('resume', 12, 'Resumed'),
])
async def test_record(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    sid: int,
    action: str
) -> None:
    add_player(client, AuthStatus.MOD)
    user = client.server.get_user(UID)
    user.set_current_stream(UID, 12)
    recorder = Mock(spec=client.stream_recorder)
    monkeypatch.setattr(client, 'stream_recorder', recorder)

    await client._on_chat(UID, f'>record {args}')

    subcommand = args.split(maxsplit=1)[0]
    assert recorder.mock_calls == [
        call.start_recording(user.info, sid, None)
        if subcommand == 'start'
        else getattr(call, f'{subcommand}_recording')(UID, sid)
    ]
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(
        f'{action} recording uid=8 sid={sid}'
    )


@pytest.mark.parametrize(('args', 'expected'), [
    ('play', call.play_recording(None)),
    ('play a.rec', call.play_recording('a.rec')),
    ('stop', call.stop_playback(None)),
    ('stop 5', call.stop_playback(5)),
    ('pause', call.pause_playback(None)),
    ('pause 5', call.pause_playback(5)),
    ('resume', call.resume_playback(None)),
    ('resume 5', call.resume_playback(5)),
], ids=str)
async def test_playback(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    expected: object
) -> None:
    add_player(client, AuthStatus.MOD)
    recorder = Mock(spec=client.stream_recorder)
    monkeypatch.setattr(client, 'stream_recorder', recorder)

    await client._on_chat(UID, f'>playback {args}')

    assert recorder.mock_calls == [expected]
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_not_awaited()


async def test_recordings(client: RoRClient, tmp_path: Path) -> None:
    add_player(client, AuthStatus.MOD)
    (tmp_path / 'a.rec').touch()

    await client._on_chat(UID, '>recordings')

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(
        'Available recordings:\na.rec'
    )


@pytest.mark.parametrize(('text', 'expected'), [
    ('hello  there', 'hello  there'),
    ('x' * SAY_MAX_BYTES, 'x' * SAY_MAX_BYTES),
    ('x' * 300, 'x' * SAY_MAX_BYTES),
    ('x' + 'é' * 200, 'x' + 'é' * 127),
    ('é' * 200, 'é' * 127),
])
async def test_say_fits_the_server(
    client: RoRClient,
    text: str,
    expected: str
) -> None:
    await client.say(UID, text)

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(f'!say 8 {expected}')
