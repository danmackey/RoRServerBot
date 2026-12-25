from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from ror_server_bot import __version__
from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import dispatcher, RoRClient, stream_recorder
from ror_server_bot.ror_bot.enums import AuthStatus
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
    ('>record', 'MOD', 'Usage: >record <start|stop|pause|resume> [sid]'),
    ('>record x', 'MOD', 'Usage: >record <start|stop|pause|resume> [sid]'),
    ('>record play', 'MOD', 'Usage: >record <start|stop|pause|resume> [sid]'),
    ('>record stop', 'MOD', 'ERROR-NO_RECORDINGS_FOR_USER-8'),
    ('>record start 99', 'MOD', 'Something went wrong with >record'),
    ('>playback play', 'NONE', NO_PERMISSION),
    ('>playback play', 'ADMIN', 'ERROR-NO_RECORDING_FOUND'),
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


async def test_movebot(client: RoRClient) -> None:
    add_player(client, AuthStatus.NONE)

    await client._on_chat(UID, '>movebot 1 2.5 3')

    assert isinstance(client.server.move_bot, AsyncMock)
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.move_bot.assert_awaited_once_with(Vector3(x=1, y=2.5, z=3))
    client.server.send_chat.assert_awaited_once_with(
        f'Moved bot to {Vector3(x=1, y=2.5, z=3)}'
    )


@pytest.mark.parametrize(('command', 'value', 'reply'), [
    ('getpos', Vector3(x=1, y=2, z=3), POSITION),
    ('getpos', None, 'Could not get your position'),
    ('getrot', None, 'Could not get your rotation'),
    ('getrot', 0, 'Your rotation is: 0.00'),
])
async def test_player_position(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    value: Vector3 | float | None,
    reply: str
) -> None:
    add_player(client, AuthStatus.NONE)
    monkeypatch.setattr(client.server, 'get_position', lambda _: value)
    monkeypatch.setattr(client.server, 'get_rotation', lambda _: value)

    await client._on_chat(UID, f'>{command}')

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)


@pytest.mark.parametrize(('text', 'expected'), [
    ('hello  there', 'hello  there'),
    ('x' * SAY_MAX_BYTES, 'x' * SAY_MAX_BYTES),
    # The server overflows a buffer on a first word of 256 bytes or more.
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
