import asyncio
import math
from pathlib import Path
from unittest.mock import AsyncMock, call, Mock

import pytest

from ror_server_bot import __version__, RORNET_MAX_PAYLOAD_LENGTH
from ror_server_bot.config import (
    Announcements,
    RoRClientConfig,
    ServerConfig,
    UserConfig,
)
from ror_server_bot.ror_bot import dispatcher, RoRClient
from ror_server_bot.ror_bot.chat import cut_text
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    AuthStatus,
    Color,
    StreamType,
)
from ror_server_bot.ror_bot.events import ChatEvent, FrameStepEvent
from ror_server_bot.ror_bot.models import (
    ActorStreamData,
    ActorStreamRegister,
    CharacterStreamRegister,
    ChatStreamRegister,
    UserInfo,
    Vector3,
)
from ror_server_bot.ror_bot.ror_client import (
    AnnouncementsHandler,
    ROLEPLAY_MAX_CHARS,
    SERVER_COMMAND_MAX_BYTES,
)

UID = 8
DRIVER_UID = 9
NO_PERMISSION = 'You do not have permission to do that'
HELP_LIST = (
    'Available commands: help, prefix, ping, pong, fps, brb, afk, back, gtg, '
    'police, ems, fire, rip,\n'
    '| kickme, version, countdown, countdown2, getpos, getrot'
)
STAFF_HELP_LIST = (
    'Available commands: help, prefix, ping, pong, fps, brb, afk, back, gtg, '
    'police, ems, fire, rip,\n'
    '| kickme, version, countdown, countdown2, cancelcountdown, movebot, '
    'rotatebot, getpos, getrot, record,\n'
    '| playback, recordings'
)
COUNTDOWN_RANGE = 'The countdown must be 1 to 10 seconds'
HELP_HINT = 'Use >help <command> for more info'
RECORD_USAGE = (
    'Usage: >record <start|stop|pause|resume> [sid] [uid] [filename]'
)
PLAYBACK_USAGE = (
    'Usage: >playback <play [filename] [loop]|stop [sid]|pause [sid]|resume '
    '[sid]>'
)
POSITION = 'Your position is: (1.00, 2.00, 3.00)'
PONG = (
    "... what are you doing? That's my text! You're supposed to say >ping, "
    'so I can say pong. Not the\n| other way around!!!'
)
RIP = (
    f'RiP {Color.CYAN}{{}}{Color.WHITE} you have been our greatest source of '
    'inspiration and courage!'
)
LONG_RIP = (
    f'RiP {Color.CYAN}{'é' * ROLEPLAY_MAX_CHARS}{Color.WHITE}\n'
    f'| {Color.WHITE}you have been our greatest source of inspiration and '
    'courage!'
)
TOO_LONG = 'Please use at most 80 characters'
KICK_REFUSED = "I can't kick you, because I'm not a moderator or admin here"
WRONG_PREFIX = 'Wrong prefix. Correct form is: '
MOVEBOT_HELP = (
    'Moves the bot to a different position on the map.\n'
    '| Usage: >movebot <x> <y> <z>'
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RoRClient:
    """A client that isn't connected and records what it sends"""
    monkeypatch.setattr(dispatcher, 'REPLY_DELAY_SEC', 0)
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1', port=12000),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix='>',
    ), tmp_path)
    monkeypatch.setattr(client.server, 'send_chat', AsyncMock())
    monkeypatch.setattr(client.server, 'move_bot', AsyncMock())
    monkeypatch.setattr(client.server, 'rotate_bot', AsyncMock())
    return client


def add_player(client: RoRClient, auth: AuthStatus) -> str:
    """Add the player, and return the name as it is in chat"""
    client.server.users.add(UserInfo(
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
    return client.server.users[UID].username_colored


@pytest.mark.parametrize(('line', 'auth', 'reply'), [
    ('>help', 'NONE', f'{HELP_LIST}\n| {HELP_HINT}'),
    ('>help', 'MOD', f'{STAFF_HELP_LIST}\n| {HELP_HINT}'),
    ('>help movebot', 'NONE', MOVEBOT_HELP),
    ('>help nope', 'NONE', 'Invalid command: nope'),
    ('>help rules', 'NONE', 'Invalid command: rules'),
    ('>help a b', 'NONE', 'Usage: >help [command]'),
    ('>prefix', 'NONE', 'The prefix for commands is: >'),
    ('>prefix x', 'NONE', 'Usage: >prefix'),
    ('>ping', 'NONE', 'pong'),
    ('>ping x', 'NONE', 'Usage: >ping'),
    ('>pong', 'NONE', PONG),
    ('>pong x', 'NONE', 'Usage: >pong'),
    ('>fps', 'NONE', 'Current FPS of the bot: 0'),
    ('>fps x', 'NONE', 'Usage: >fps'),
    ('>brb', 'NONE', '{player} will brb!'),
    ('>afk', 'NONE', '{player} is afk'),
    ('>back', 'NONE', '{player} is back'),
    ('>gtg', 'NONE', '{player} is gtg'),
    ('>gtg x', 'NONE', 'Usage: >gtg'),
    (
        '>police  !kick 5 x',
        'NONE',
        '{player} is requesting law enforcement at !kick 5 x'
    ),
    ('>police', 'NONE', 'Usage: >police <location>'),
    (
        '>EMS the bridge',
        'NONE',
        '{player} is requesting emergency medical services at the bridge'
    ),
    ('>ems', 'NONE', 'Usage: >ems <location>'),
    (
        '>fire town',
        'NONE',
        '{player} is requesting the fire department at town'
    ),
    ('>fire', 'NONE', 'Usage: >fire <location>'),
    ('>rip !kick 5 x', 'NONE', RIP.format('!kick 5 x')),
    ('>rip', 'NONE', 'Usage: >rip <name>'),
    (
        f'>rip {'é' * ROLEPLAY_MAX_CHARS}',
        'NONE',
        LONG_RIP
    ),
    (f'>rip {'é' * (ROLEPLAY_MAX_CHARS + 1)}', 'NONE', TOO_LONG),
    (f'>police {'a ' * ROLEPLAY_MAX_CHARS}', 'NONE', TOO_LONG),
    ('>kickme', 'NONE', KICK_REFUSED),
    ('>kickme x', 'NONE', 'Usage: >kickme'),
    ('>rules', 'NONE', f'{WRONG_PREFIX}!rules'),
    ('>MOTD please', 'NONE', f'{WRONG_PREFIX}!motd'),
    ('>vehiclelimit', 'NONE', f'{WRONG_PREFIX}!vehiclelimit'),
    ('>boost', 'NONE', f'{WRONG_PREFIX}!boost'),
    ('>boost2', 'NONE', f'{WRONG_PREFIX}!boost2'),
    ('>boost3', 'NONE', f'{WRONG_PREFIX}!boost3'),
    ('>boost4', 'NONE', f'{WRONG_PREFIX}!boost4'),
    ('>version', 'NONE', f'RoR Server Bot v{__version__}'),
    ('>version x', 'NONE', 'Usage: >version'),
    ('>countdown 0', 'NONE', COUNTDOWN_RANGE),
    ('>countdown -1', 'NONE', COUNTDOWN_RANGE),
    ('>countdown 11', 'NONE', COUNTDOWN_RANGE),
    ('>countdown 99999999', 'ADMIN', COUNTDOWN_RANGE),
    ('>countdown x', 'NONE', 'Usage: >countdown [1-10]'),
    ('>countdown 5.5', 'NONE', 'Usage: >countdown [1-10]'),
    ('>countdown 1 2', 'NONE', 'Usage: >countdown [1-10]'),
    ('>countdown2 5', 'NONE', 'Usage: >countdown2'),
    ('>cancelcountdown', 'NONE', NO_PERMISSION),
    ('>cancelcountdown', 'MOD', 'No countdown is running'),
    ('>cancelcountdown', 'ADMIN', 'No countdown is running'),
    ('>cancelcountdown x', 'MOD', 'Usage: >cancelcountdown'),
    ('>movebot 1 2 3', 'NONE', NO_PERMISSION),
    ('>movebot 1 2 3', 'ADMIN', 'Moved bot to (1.0, 2.0, 3.0)'),
    ('>movebot 1 2', 'MOD', 'Usage: >movebot <x> <y> <z>'),
    ('>movebot 1 2 x', 'MOD', 'Usage: >movebot <x> <y> <z>'),
    ('>rotatebot 90', 'NONE', NO_PERMISSION),
    ('>rotatebot 90', 'ADMIN', 'Rotated bot to 90.0'),
    ('>rotatebot x', 'MOD', 'Usage: >rotatebot <rotation>'),
    ('>getpos x', 'NONE', 'Usage: >getpos [sid]'),
    ('>getpos 1 2', 'NONE', 'Usage: >getpos [sid]'),
    ('>getpos 99', 'NONE', 'You have no stream with that ID'),
    ('>getrot x', 'NONE', 'Usage: >getrot'),
    ('>record start', 'NONE', NO_PERMISSION),
    ('>record', 'MOD', RECORD_USAGE),
    ('>record x', 'MOD', RECORD_USAGE),
    ('>record play', 'MOD', RECORD_USAGE),
    ('>record stop 12', 'MOD', 'Nothing is being recorded for user 8'),
    ('>record stop x', 'MOD', RECORD_USAGE),
    ('>record stop 12 x', 'MOD', RECORD_USAGE),
    ('>record stop 12 8 x', 'MOD', RECORD_USAGE),
    ('>record stop 12 8 9', 'MOD', RECORD_USAGE),
    ('>record pause 12', 'MOD', 'Nothing is being recorded for user 8'),
    ('>record resume 12', 'MOD', 'Nothing is being recorded for user 8'),
    ('>record start 99', 'MOD', 'Could not find that stream'),
    ('>record start 99 lap', 'MOD', 'Could not find that stream'),
    ('>record start 12 8 9', 'MOD', RECORD_USAGE),
    ('>record start x lap', 'MOD', RECORD_USAGE),
    ('>record start lap', 'MOD', 'Could not find your current stream'),
    ('>playback play', 'NONE', NO_PERMISSION),
    ('>playback play', 'ADMIN', 'There are no recordings to play'),
    ('>playback x', 'MOD', PLAYBACK_USAGE),
    ('>playback start', 'MOD', PLAYBACK_USAGE),
    ('>playback play loop', 'ADMIN', 'There are no recordings to play'),
    ('>playback play a.rec', 'MOD', 'Could not find that recording'),
    ('>playback play a.rec x', 'MOD', PLAYBACK_USAGE),
    ('>playback play loop a.rec', 'MOD', PLAYBACK_USAGE),
    ('>playback stop x', 'MOD', PLAYBACK_USAGE),
    ('>playback stop 5 6', 'MOD', PLAYBACK_USAGE),
    ('>playback stop', 'MOD', 'Nothing is playing'),
    ('>playback pause', 'MOD', 'Nothing is playing'),
    ('>playback resume', 'MOD', 'Nothing is playing'),
    ('>playback stop 5', 'MOD', 'There is no playback with stream ID 5'),
    ('>playback pause 5', 'MOD', 'There is no playback with stream ID 5'),
    ('>playback resume 5', 'MOD', 'There is no playback with stream ID 5'),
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

    await client._on_chat(ChatEvent(UID, line))

    send_chat = client.server.send_chat
    assert isinstance(send_chat, AsyncMock)
    # Each line of the reply is a message of its own.
    assert send_chat.await_args_list == [
        call(line) for line in reply.replace('{player}', player).split('\n')
    ]


@pytest.mark.parametrize('name', ['say', 'give', 'r'])
async def test_dropped_legacy_commands_are_ignored(
    client: RoRClient,
    name: str
) -> None:
    add_player(client, AuthStatus.ADMIN)

    await client._on_chat(ChatEvent(UID, f'>{name} x'))

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_not_awaited()


async def test_configured_prefix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path
) -> None:
    monkeypatch.setattr(dispatcher, 'REPLY_DELAY_SEC', 0)
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1', port=12000),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix='bot:',
    ), tmp_path)
    send_chat = AsyncMock()
    monkeypatch.setattr(client.server, 'send_chat', send_chat)
    add_player(client, AuthStatus.MOD)

    await client._on_chat(ChatEvent(UID, 'bot:help'))
    await client._on_chat(ChatEvent(UID, 'bot:help ping'))
    await client._on_chat(ChatEvent(UID, 'bot:pong'))
    await client._on_chat(ChatEvent(UID, 'bot:rules'))

    assert send_chat.await_args_list[-6:] == [
        call('| Use bot:help <command> for more info'),
        call('Pings the bot.'),
        call('| Usage: bot:ping'),
        call(
            "... what are you doing? That's my text! You're supposed to say "
            'bot:ping, so I can say pong. Not the'
        ),
        call('| other way around!!!'),
        call('Wrong prefix. Correct form is: !rules'),
    ]


async def test_movebot(client: RoRClient) -> None:
    add_player(client, AuthStatus.MOD)

    await client._on_chat(ChatEvent(UID, '>movebot 1 2.5 3'))

    assert isinstance(client.server.move_bot, AsyncMock)
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.move_bot.assert_awaited_once_with(Vector3(x=1, y=2.5, z=3))
    client.server.send_chat.assert_awaited_once_with(
        'Moved bot to (1.0, 2.5, 3.0)'
    )


async def test_rotatebot(client: RoRClient) -> None:
    add_player(client, AuthStatus.MOD)

    await client._on_chat(ChatEvent(UID, '>rotatebot 90'))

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
    command: str,
    value: Vector3 | float | None,
    reply: str
) -> None:
    add_player(client, AuthStatus.NONE)
    user = client.server.users[UID]
    # Only the current stream has the value.
    for sid in 5, 6:
        user.add_stream(CharacterStreamRegister(
            type=StreamType.CHARACTER,
            status=0,
            origin_source_id=UID,
            origin_stream_id=sid,
            name='default',
            reg_data='',
        ))
    user.set_current_stream(UID, 6)
    stream = user.get_stream(6)
    stream.position = value if isinstance(value, Vector3) else None
    stream.rotation = None if isinstance(value, Vector3) else value

    await client._on_chat(ChatEvent(UID, f'>{command}'))

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)


@pytest.mark.parametrize(('command', 'reply'), [
    ('getpos', 'Could not get your position'),
    ('getrot', 'Could not get your rotation'),
    ('record start', 'Could not find your current stream'),
    ('record stop', 'Could not find your current stream'),
    ('record start 5', 'Could not find that stream'),
    ('record start 5 99', 'Could not find that stream'),
])
async def test_no_current_stream(
    client: RoRClient,
    caplog: pytest.LogCaptureFixture,
    command: str,
    reply: str
) -> None:
    add_player(client, AuthStatus.MOD)

    await client._on_chat(ChatEvent(UID, f'>{command}'))

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)
    assert not [
        record for record in caplog.records if record.levelname == 'ERROR'
    ]


@pytest.mark.parametrize('command', ['getpos', 'getrot', 'record start'])
async def test_passenger_of_a_driver_who_left(
    client: RoRClient,
    caplog: pytest.LogCaptureFixture,
    command: str
) -> None:
    add_player(client, AuthStatus.MOD)
    client.server.users[UID].set_current_stream(UID + 1, 12)

    await client._on_chat(ChatEvent(UID, f'>{command}'))

    assert isinstance(client.server.send_chat, AsyncMock)
    [reply] = client.server.send_chat.await_args_list
    assert reply.args[0].startswith('Could not ')
    assert not [
        record for record in caplog.records if record.levelname == 'ERROR'
    ]


async def test_getpos_of_a_stream(client: RoRClient) -> None:
    add_player(client, AuthStatus.NONE)
    user = client.server.users[UID]
    user.add_stream(CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=0,
        origin_source_id=UID,
        origin_stream_id=5,
        name='default',
        reg_data='',
    ))
    user.add_stream(ChatStreamRegister(
        type=StreamType.CHAT,
        status=0,
        origin_source_id=UID,
        origin_stream_id=6,
        name='default',
        reg_data='',
    ))

    await client._on_chat(ChatEvent(UID, '>getpos 5'))
    user.set_position(5, Vector3(x=1, y=2, z=3))
    for sid in 5, 6:
        client._dispatcher.forget_user(UID)
        await client._on_chat(ChatEvent(UID, f'>getpos {sid}'))

    assert isinstance(client.server.send_chat, AsyncMock)
    assert client.server.send_chat.await_args_list == [
        call('Could not get the position of that stream'),
        call('The position of stream 5 is: (1.00, 2.00, 3.00)'),
        call('Could not get the position of that stream'),
    ]


async def test_fps(client: RoRClient) -> None:
    add_player(client, AuthStatus.MOD)
    send_chat = client.server.send_chat
    assert isinstance(send_chat, AsyncMock)

    # 0.0625 has an exact binary form, so 16 steps are exactly a second.
    for delta, steps in ((0.0625, 16), (0.125, 7), (0.125, 1)):
        for _ in range(steps):
            await client._on_frame_step(FrameStepEvent(delta))
        await client._on_chat(ChatEvent(UID, '>fps'))

    assert send_chat.await_args_list == [
        call('Current FPS of the bot: 16'),
        call('Current FPS of the bot: 16'),
        call('Current FPS of the bot: 8'),
    ]


@pytest.mark.parametrize(('command', 'seconds'), [
    ('countdown 1', 1),
    ('countdown 2', 2),
    ('countdown 10', 10),
    ('countdown', 3),
    ('countdown2', 5),
])
async def test_countdown(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    seconds: int
) -> None:
    player = add_player(client, AuthStatus.NONE)
    events = Mock()
    events.send_chat = client.server.send_chat
    events.sleep = AsyncMock()
    monkeypatch.setattr(asyncio, 'sleep', events.sleep)

    await client._on_chat(ChatEvent(UID, f'>{command}'))

    expected = [
        call.sleep(dispatcher.REPLY_DELAY_SEC),
        call.send_chat(f'{player} started a {seconds} second countdown!'),
    ]
    for remaining in range(seconds, 0, -1):
        expected += [
            call.send_chat(f'{Color.RED}\t{remaining}'),
            call.sleep(1),
        ]
    expected.append(call.send_chat(f'{Color.GREEN}\tGO!!!'))
    assert events.mock_calls == expected


async def test_countdown_right_after_cancel(client: RoRClient) -> None:
    player = add_player(client, AuthStatus.MOD)
    send_chat = client.server.send_chat
    assert isinstance(send_chat, AsyncMock)

    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(
            client._on_chat(ChatEvent(UID, '>countdown2'))
        )
        while send_chat.await_count < 2:
            await asyncio.sleep(0)
        send_chat.reset_mock()

        # These run before the canceled task gets to clean up.
        tasks.create_task(client._on_chat(ChatEvent(UID, '>cancelcountdown')))
        second = tasks.create_task(
            client._on_chat(ChatEvent(UID, '>countdown 4'))
        )
        await asyncio.wait([first])
        await client._on_chat(ChatEvent(UID, '>countdown2'))

        assert send_chat.await_args_list == [
            call('Countdown canceled'),
            call(f'{player} started a 4 second countdown!'),
            call(f'{Color.RED}\t4'),
            call('A countdown is already running'),
        ]
        second.cancel()


@pytest.mark.parametrize(('args', 'expected', 'reply'), [
    (
        'start',
        call.start_recording(8, 12, None),
        'Started recording uid=8 sid=12'
    ),
    (
        'start 5',
        call.start_recording(8, 5, None),
        'Started recording uid=8 sid=5'
    ),
    (
        'start 5 9',
        call.start_recording(9, 5, None),
        'Started recording uid=9 sid=5'
    ),
    (
        'start lap',
        call.start_recording(8, 12, 'lap'),
        'Started recording uid=8 sid=12'
    ),
    (
        'start 5 1_0',
        call.start_recording(8, 5, '1_0'),
        'Started recording uid=8 sid=5'
    ),
    (
        'start 5 9 7.rec',
        call.start_recording(9, 5, '7.rec'),
        'Started recording uid=9 sid=5'
    ),
    (
        'stop',
        call.stop_recording(8, 12),
        'Stopped recording uid=8 sid=12, saved as lap.rec'
    ),
    (
        'pause 5',
        call.pause_recording(8, 5),
        'Paused recording uid=8 sid=5'
    ),
    (
        'resume',
        call.resume_recording(8, 12),
        'Resumed recording uid=8 sid=12'
    ),
], ids=str)
async def test_record(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    expected: object,
    reply: str
) -> None:
    add_player(client, AuthStatus.MOD)
    user = client.server.users[UID]
    user.set_current_stream(UID, 12)
    recorder = Mock(spec=client.stream_recorder)
    recorder.stop_recording.return_value = 'lap.rec'
    monkeypatch.setattr(client, 'stream_recorder', recorder)

    await client._on_chat(ChatEvent(UID, f'>record {args}'))

    assert recorder.mock_calls == [expected]
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)


def add_passenger(client: RoRClient) -> None:
    """Add the player as a passenger of `DRIVER_UID`"""
    add_player(client, AuthStatus.MOD)
    users = client.server.users
    users.add(
        users[UID].info.model_copy(update={'unique_id': DRIVER_UID})
    )
    # The passenger has a vehicle with the same stream id.
    for uid in UID, DRIVER_UID:
        users[uid].add_stream(ActorStreamRegister(
            type=StreamType.ACTOR,
            status=ActorStreamStatus.UNKNOWN,
            origin_source_id=uid,
            origin_stream_id=12,
            name='a.truck',
            buffer_size=0,
            timestamp=0,
            skin='',
            section_config='',
        ))
    users[UID].set_current_stream(DRIVER_UID, 12)


@pytest.mark.parametrize(('command', 'reply'), [
    ('getpos', POSITION),
    ('getrot', 'Your rotation is only available on foot'),
])
async def test_passenger_position(
    client: RoRClient,
    command: str,
    reply: str
) -> None:
    add_passenger(client)
    client.server.users[DRIVER_UID].set_position(12, Vector3(x=1, y=2, z=3))

    await client._on_chat(ChatEvent(UID, f'>{command}'))

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)


@pytest.mark.parametrize('args', ['', ' 12 9'])
async def test_does_not_record_the_bots_vehicle(
    client: RoRClient,
    args: str
) -> None:
    add_passenger(client)
    client.server._unique_id = DRIVER_UID

    await client._on_chat(ChatEvent(UID, f'>record start{args}'))

    assert not client.stream_recorder.recordings
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(
        "!say 8 I can't record my own vehicles"
    )


async def test_does_not_record_a_character(client: RoRClient) -> None:
    add_player(client, AuthStatus.MOD)
    user = client.server.users[UID]
    user.add_stream(CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=0,
        origin_source_id=UID,
        origin_stream_id=5,
        name='default',
        reg_data='',
    ))
    user.set_current_stream(UID, 5)

    await client._on_chat(ChatEvent(UID, '>record start'))

    assert not client.stream_recorder.recordings
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(
        'I can only record vehicles'
    )


@pytest.mark.parametrize(('args', 'is_own'), [
    ('', False),
    (' 12', True),
])
async def test_passenger_records_the_drivers_vehicle(
    client: RoRClient,
    args: str,
    is_own: bool
) -> None:
    add_passenger(client)
    users = client.server.users
    owner = UID if is_own else DRIVER_UID

    await client._on_chat(ChatEvent(UID, f'>record start{args}'))

    [(key, session)] = client.stream_recorder.recordings.items()
    assert key == (owner, 12)
    assert session.recording.user.unique_id == owner
    assert session.recording.stream is users[owner].get_stream(12).register
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(
        f'Started recording uid={owner} sid=12'
    )

    for subcommand in 'stop', 'pause', 'resume':
        await client._on_chat(ChatEvent(UID, f'>record {subcommand} 13'))
        client.server.send_chat.assert_awaited_with(
            'Stream 13 of user 8 is not being recorded' if is_own
            else 'Nothing is being recorded for user 8'
        )

    for subcommand, is_recording in ('pause', False), ('resume', True):
        await client._on_chat(ChatEvent(UID, f'>record {subcommand}{args}'))
        assert session.is_recording is is_recording

    session.recording.frames.append(
        ActorStreamData.from_bytes(bytes(ActorStreamData.calc_size()))
    )
    await client._on_chat(ChatEvent(UID, f'>record stop{args}'))
    assert not client.stream_recorder.recordings


@pytest.mark.parametrize(('args', 'expected', 'reply'), [
    (
        'play',
        call.play_recording(None, loop=False),
        'Started playback sid=5 of a.rec'
    ),
    (
        'play a',
        call.play_recording('a', loop=False),
        'Started playback sid=5 of a.rec'
    ),
    (
        'play loop',
        call.play_recording(None, loop=True),
        'Started playback sid=5 of a.rec in a loop'
    ),
    (
        'play a.rec loop',
        call.play_recording('a.rec', loop=True),
        'Started playback sid=5 of a.rec in a loop'
    ),
    ('stop', call.stop_playback(None), 'Stopped playback sid=5, 6'),
    ('stop 5', call.stop_playback(5), 'Stopped playback sid=5'),
    ('pause', call.pause_playback(None), 'Paused playback sid=5, 6'),
    ('pause 5', call.pause_playback(5), 'Paused playback sid=5'),
    ('resume', call.resume_playback(None), 'Resumed playback sid=5, 6'),
    ('resume 5', call.resume_playback(5), 'Resumed playback sid=5'),
], ids=str)
async def test_playback(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    expected: object,
    reply: str
) -> None:
    add_player(client, AuthStatus.MOD)
    recorder = Mock(spec=client.stream_recorder)
    playbacks = [Mock(stream_id=5), Mock(stream_id=6)]
    playbacks[0].recording.filename = Path('a.rec')
    recorder.play_recording.return_value = playbacks[0]
    for method in 'stop', 'pause', 'resume':
        getattr(recorder, f'{method}_playback').side_effect = (
            lambda sid: playbacks if sid is None else playbacks[:1]
        )
    monkeypatch.setattr(client, 'stream_recorder', recorder)

    await client._on_chat(ChatEvent(UID, f'>playback {args}'))

    assert recorder.mock_calls == [expected]
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(reply)


async def test_records_the_vehicle_of_another_player(
    client: RoRClient,
    tmp_path: Path
) -> None:
    add_passenger(client)
    client.server.users[UID].set_current_stream(UID, 12)

    await client._on_chat(ChatEvent(UID, f'>record start 12 {DRIVER_UID} lap'))

    [(key, session)] = client.stream_recorder.recordings.items()
    assert key == (DRIVER_UID, 12)
    session.recording.frames.append(
        ActorStreamData.from_bytes(bytes(ActorStreamData.calc_size()))
    )
    await client._on_chat(ChatEvent(UID, f'>record stop 12 {DRIVER_UID}'))
    assert [path.name for path in tmp_path.iterdir()] == ['lap.rec']

    await client._on_chat(ChatEvent(UID, '>record start lap'))
    await client._on_chat(ChatEvent(UID, '>record start ../lap'))
    assert isinstance(client.server.send_chat, AsyncMock)
    replies = [
        args.args[0] for args in client.server.send_chat.await_args_list
    ]
    assert replies == [
        'Started recording uid=9 sid=12',
        'Stopped recording uid=9 sid=12, saved as lap.rec',
        'There already is a recording with that name',
        'That is not a valid filename',
    ]


async def test_passenger_stops_recording_after_getting_out(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    add_player(client, AuthStatus.MOD)
    client.server.users[UID].set_current_stream(UID, 11)
    recorder = Mock(spec=client.stream_recorder)
    recorder.stop_recording.return_value = 'a.rec'
    monkeypatch.setattr(client, 'stream_recorder', recorder)

    await client._on_chat(ChatEvent(UID, '>record stop 12 9'))

    assert recorder.mock_calls == [call.stop_recording(9, 12)]


async def test_recordings(client: RoRClient, tmp_path: Path) -> None:
    add_player(client, AuthStatus.MOD)
    (tmp_path / 'a.rec').touch()

    await client._on_chat(ChatEvent(UID, '>recordings'))

    assert isinstance(client.server.send_chat, AsyncMock)
    assert client.server.send_chat.await_args_list == [
        call('Available recordings:'),
        call('| a.rec'),
    ]


def test_announcements_rotate() -> None:
    handler = AnnouncementsHandler(Announcements(
        delay=2,
        enabled=True,
        messages=['one', 'two', 'three'],
        color=Color.CYAN,
    ))

    assert [handler.try_next(1) for _ in range(8)] == [
        None,
        f'{Color.CYAN}ANNOUNCEMENT: one',
        None,
        f'{Color.CYAN}ANNOUNCEMENT: two',
        None,
        f'{Color.CYAN}ANNOUNCEMENT: three',
        None,
        f'{Color.CYAN}ANNOUNCEMENT: one',
    ]


@pytest.mark.parametrize('announcements', [
    Announcements(delay=1, enabled=False, messages=['one']),
    Announcements(delay=1, enabled=True, messages=[]),
], ids=['disabled', 'empty'])
def test_no_announcements(announcements: Announcements) -> None:
    handler = AnnouncementsHandler(announcements)

    assert [handler.try_next(1) for _ in range(3)] == [None] * 3


async def test_announcement_is_split(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client, '_announcements_handler', AnnouncementsHandler(
        Announcements(
            delay=1,
            enabled=True,
            messages=['x' * 79 + '\nsecond ' + 'y' * 99],
            color=Color.YELLOW,
        )
    ))

    await client._on_frame_step(FrameStepEvent(1))

    assert isinstance(client.server.send_chat, AsyncMock)
    assert client.server.send_chat.await_args_list == [
        call(f'{Color.YELLOW}ANNOUNCEMENT: {'x' * 79}'),
        call(f'| {Color.YELLOW}second'),
        call(f'| {Color.YELLOW}{'y' * 99}'),
    ]


@pytest.mark.parametrize(('auth', 'prefix'), [
    (AuthStatus.MOD, '!say 8 '),
    (AuthStatus.NONE, ''),
])
async def test_error_reply_is_one_message(
    client: RoRClient,
    monkeypatch: pytest.MonkeyPatch,
    auth: AuthStatus,
    prefix: str
) -> None:
    monkeypatch.setattr(RoRClient, 'auth_status', auth)
    # The longest line that a server passes on, with a server command where
    # a split would put it at the start of a message.
    line = '>-' + 'é' * 82 + '\n!kick 5 x ' + 'é' * 4000
    line = cut_text(line, RORNET_MAX_PAYLOAD_LENGTH)
    assert len(line.encode()) == RORNET_MAX_PAYLOAD_LENGTH

    await client.send_error_reply(UID, f'Invalid command: {line}')

    text = 'Invalid command: >-' + 'é' * 82 + '\n!kick 5 x ' + 'é' * 30
    size = len(text.encode())
    assert SERVER_COMMAND_MAX_BYTES - 1 <= size <= SERVER_COMMAND_MAX_BYTES
    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(prefix + text)


@pytest.mark.parametrize('command', ['kick', 'ban'])
async def test_server_commands_are_not_split(
    client: RoRClient,
    command: str
) -> None:
    reason = 'a\n' + 'word ' * 40

    await getattr(client, command)(UID, reason)

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(f'!{command} 8 {reason}')


@pytest.mark.parametrize('command', ['say', 'kick', 'ban'])
@pytest.mark.parametrize(('text', 'expected'), [
    ('hello  there', 'hello  there'),
    ('x' * SERVER_COMMAND_MAX_BYTES, 'x' * SERVER_COMMAND_MAX_BYTES),
    ('x' * 300, 'x' * SERVER_COMMAND_MAX_BYTES),
    ('x' + 'é' * 200, 'x' + 'é' * 127),
    ('é' * 200, 'é' * 127),
])
async def test_server_commands_fit_the_server(
    client: RoRClient,
    command: str,
    text: str,
    expected: str
) -> None:
    await getattr(client, command)(UID, text)

    assert isinstance(client.server.send_chat, AsyncMock)
    client.server.send_chat.assert_awaited_once_with(
        f'!{command} 8 {expected}'
    )
