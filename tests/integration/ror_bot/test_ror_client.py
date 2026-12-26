import asyncio
import errno
import logging
import math
import struct
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ror_server_bot import RORNET_MAX_PAYLOAD_LENGTH
from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import dispatcher, RoRClient
from ror_server_bot.ror_bot.enums import AuthStatus, Color, MessageType
from ror_server_bot.ror_bot.models import (
    CharacterPositionStreamData,
    UserInfo,
    Vector3,
)
from ror_server_bot.ror_bot.ror_connection import ConnectionRejectedError
from tests.integration.fake_server import connected, FakeRoRServer, Frame


def get_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Get what the bot logged at `ERROR`"""
    return [
        record.message for record in caplog.records
        if record.levelno == logging.ERROR
    ]


def make_client(
    server: FakeRoRServer,
    tries: int = 2,
    prefix: str = '>',
    **fields: Any
) -> RoRClient:
    """A client for the fake server that has not connected"""
    return RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        # Skips validation, which rejects ephemeral ports until #54.
        server=ServerConfig.model_construct(
            host=server.host,
            port=server.port,
        ),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix=prefix,
        reconnection_interval=0,
        reconnection_tries=tries,
        **fields,
    ))


def make_player(
    username: str = 'player',
    auth: AuthStatus = AuthStatus.NONE
) -> UserInfo:
    """A player with user id 8"""
    return UserInfo(
        unique_id=8,
        auth_status=auth,
        username=username,
        user_token='',
        server_password='',
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    )


async def test_retry_after_refused_connection(
    stopped_server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    client = make_client(stopped_server)

    open_connection = asyncio.open_connection
    refusals = 0

    async def start_server_after_refusal(*args: Any, **kwargs: Any) -> Any:
        nonlocal refusals
        try:
            return await open_connection(*args, **kwargs)
        except ConnectionRefusedError:
            refusals += 1
            await stopped_server.start()
            raise

    monkeypatch.setattr(asyncio, 'open_connection', start_server_after_refusal)

    async with connected(client):
        assert client.server.is_connected
        assert refusals == 1
    assert get_errors(caplog) == []


@pytest.mark.parametrize('tries', [1, 3])
async def test_gives_up_after_every_try(
    stopped_server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tries: int
) -> None:
    open_connection = AsyncMock(wraps=asyncio.open_connection)
    monkeypatch.setattr(asyncio, 'open_connection', open_connection)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, 'sleep', sleep)

    client = make_client(stopped_server, tries)
    with pytest.raises(ConnectionError, match=f'after {tries} attempts') as e:
        await client.__aenter__()

    assert open_connection.await_count == tries
    # It doesn't wait after the last try.
    assert sleep.await_count == tries - 1
    assert isinstance(e.value.__cause__, ConnectionRefusedError)
    (error,) = get_errors(caplog)
    assert error == (
        f'Could not connect to {client.server.address} '
        f'after {tries} attempts: {e.value.__cause__!a}'
    )


@pytest.mark.parametrize('error', [
    TimeoutError(),
    OSError(errno.ENETUNREACH, 'Network is unreachable'),
])
async def test_retry_after_connect_error(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    error: OSError
) -> None:
    streams = await asyncio.open_connection(server.host, server.port)
    monkeypatch.setattr(
        asyncio,
        'open_connection',
        AsyncMock(side_effect=[error, streams])
    )

    async with connected(make_client(server)) as client:
        assert client.server.is_connected


@pytest.mark.parametrize('request_type', [
    MessageType.HELLO,
    MessageType.USER_INFO,
])
@pytest.mark.parametrize('is_dropped', [True, False], ids=['drop', 'silence'])
async def test_retry_after_failed_handshake(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    request_type: MessageType,
    is_dropped: bool
) -> None:
    get_reply = server._get_reply
    failures = 0

    def fail_once(frame: Frame) -> Frame | None:
        nonlocal failures
        if frame.type != request_type or failures:
            return get_reply(frame)
        failures += 1
        if is_dropped:
            raise ConnectionError  # closes the connection
        return None

    monkeypatch.setattr(server, '_get_reply', fail_once)
    client = make_client(server)
    if not is_dropped:
        client.server._handshake_timeout = 0.2

    async with connected(client):
        assert client.server.is_connected
        assert failures == 1


async def test_rejection_is_not_retried(
    server: FakeRoRServer,
    caplog: pytest.LogCaptureFixture
) -> None:
    server.hello_reply = Frame(MessageType.WRONG_VERSION)

    with pytest.raises(ConnectionRejectedError, match='Wrong version'):
        await make_client(server).__aenter__()

    await server.receive(MessageType.HELLO)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await server.receive(MessageType.HELLO)

    (error,) = get_errors(caplog)
    assert error.endswith(': Wrong version')


async def test_server_cannot_run_commands(server: FakeRoRServer) -> None:
    async with connected(make_client(server)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player().pack(), 8)
        )
        await server.send(Frame(MessageType.CHAT, b'>version', source=-1))
        await server.send(Frame(MessageType.CHAT, b'>ping', source=8))

        # The bot answers in order, so an answer to the server comes first.
        reply = await server.receive(MessageType.CHAT)
        assert reply.payload == b'pong'


@pytest.mark.parametrize(('prefix', 'other'), [('-', '>'), ('>', '-')])
async def test_bot_answers_only_to_its_prefix(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
    other: str
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)

    async with connected(make_client(server, prefix=prefix)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player().pack(), 8)
        )
        for line in (f'{prefix}_-', f'{other}ping', f'{prefix}prefix'):
            await server.send(Frame(MessageType.CHAT, line.encode(), 8))

        # An answer to one of the first two lines would come first.
        reply = await server.receive(MessageType.CHAT)
        assert reply.payload.decode() == (
            f'The prefix for commands is: {prefix}'
        )


@pytest.mark.parametrize(('auth', 'is_allowed'), [
    (AuthStatus.NONE, False),
    (AuthStatus.RANKED, False),
    (AuthStatus.BOT, False),
    (AuthStatus.BANNED, False),
    (AuthStatus.ADMIN, True),
    (AuthStatus.MOD, True),
    (AuthStatus.ADMIN | AuthStatus.RANKED, True),
    (AuthStatus.MOD | AuthStatus.RANKED, True),
])
async def test_recording_commands_need_moderator(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    auth: AuthStatus,
    is_allowed: bool
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)
    player = make_player(auth=auth)
    # The arguments are wrong, so an allowed command has no side effects.
    expected = (
        b'Usage: ' if is_allowed
        else b'You do not have permission to do that'
    )

    async with connected(make_client(server)):
        await server.send(Frame(MessageType.USER_INFO, player.pack(), 8))

        for command in (b'>record', b'>playback', b'>recordings extra'):
            await server.send(Frame(MessageType.CHAT, command, 8))
            reply = await server.receive(MessageType.CHAT)
            assert reply.payload.startswith(expected), command


@pytest.mark.parametrize(('auth', 'command', 'reply'), [
    ('NONE', 'movebot 1 2 3', 'You do not have permission to do that'),
    ('NONE', 'rotatebot 90', 'You do not have permission to do that'),
    ('MOD', 'movebot nan 0 0', 'Usage: >movebot <x> <y> <z>'),
    ('MOD', 'movebot 0 inf 0', 'Usage: >movebot <x> <y> <z>'),
    ('MOD', 'movebot 0 0 -inf', 'Usage: >movebot <x> <y> <z>'),
    ('MOD', 'movebot 1e300 0 0', 'Usage: >movebot <x> <y> <z>'),
    ('MOD', 'movebot 0 0 -1e300', 'Usage: >movebot <x> <y> <z>'),
    ('MOD', 'rotatebot nan', 'Usage: >rotatebot <rotation>'),
    ('MOD', 'rotatebot inf', 'Usage: >rotatebot <rotation>'),
    ('MOD', 'rotatebot -inf', 'Usage: >rotatebot <rotation>'),
    ('MOD', 'rotatebot 1e300', 'Usage: >rotatebot <rotation>'),
])
async def test_refused_move_keeps_the_bot_in_place(
    server: FakeRoRServer,
    auth: str,
    command: str,
    reply: str
) -> None:
    position = Vector3(x=1.5, y=-2.25, z=512.125)
    client = make_client(
        server,
        spawn_position=list(position),
        spawn_rotation=90
    )
    client.server._heartbeat_interval = 0.05
    rotation = math.radians(90)
    player = make_player(auth=AuthStatus[auth])

    async with connected(client):
        await server.send(Frame(MessageType.USER_INFO, player.pack(), 8))
        await server.send(Frame(MessageType.CHAT, f'>{command}'.encode(), 8))
        chat = await server.receive(MessageType.CHAT)
        assert chat.payload == reply.encode()

        assert client.server.character.position == position
        assert client.server.character.rotation == rotation

        # Long enough for heartbeats that follow the reply.
        end = asyncio.get_running_loop().time() + 0.5
        while asyncio.get_running_loop().time() < end:
            frame = await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
            data = CharacterPositionStreamData.from_bytes(frame.payload)
            assert data.position == position
            assert data.rotation == pytest.approx(rotation)


async def test_position_and_rotation_on_foot_and_in_a_vehicle(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)
    driver = make_player('driver').model_copy(update={'unique_id': 9})
    walk = struct.pack('<i3f2f10s', 1, 1, 2, 3, math.pi / 2, 0, b'Walk')
    drive = struct.pack('<i3fi3f2I3f', *[0] * 10, 4, 5, 6)
    attach = struct.pack('<4i', 2, 9, 12, 0)
    detach = struct.pack('<i', 3)

    async def check(uid: int, position: str, rotation: str) -> None:
        for command, expected in (
            (b'>getpos', position),
            (b'>getrot', rotation),
        ):
            await server.send(Frame(MessageType.CHAT, command, uid))
            reply = await server.receive(MessageType.CHAT)
            assert reply.payload.decode() == expected

    async with connected(make_client(server)):
        for player in make_player(), driver:
            uid = player.unique_id
            await server.send(
                Frame(MessageType.USER_INFO, player.pack(), uid)
            )
            register = struct.pack('<4i128s128s', 1, 0, uid, 11, b'', b'')
            await server.send(
                Frame(MessageType.STREAM_REGISTER, register, uid, 11)
            )
        register = struct.pack(
            '<4i128s128s', 0, 0, 9, 12, b'agorao.truck', b''
        )
        await server.send(Frame(MessageType.STREAM_REGISTER, register, 9, 12))

        # Out of a vehicle that the player was in before the bot joined.
        await server.send(Frame(MessageType.STREAM_DATA, detach, 8, 11))
        await check(
            8,
            'Could not get your position',
            'Could not get your rotation'
        )

        on_foot = (
            'Your position is: (1.00, 2.00, 3.00)',
            'Your rotation is: 90.00',
        )
        for uid in 8, 9:
            await server.send(Frame(MessageType.STREAM_DATA, walk, uid, 11))
            await check(uid, *on_foot)

        await server.send(Frame(MessageType.STREAM_DATA, drive, 9, 12))
        for uid in 8, 9:
            await server.send(Frame(MessageType.STREAM_DATA, attach, uid, 11))
            await check(
                uid,
                'Your position is: (4.00, 5.00, 6.00)',
                'Your rotation is only available on foot'
            )

        await server.send(Frame(MessageType.STREAM_DATA, detach, 8, 11))
        await check(8, *on_foot)


@pytest.mark.parametrize('command', [
    'brb',
    'afk',
    'gtg',
    'back',
    'countdown 1',
    'countdown2',
    'police !kick 5 x',
    'ems !kick 5 x',
    'fire !kick 5 x',
    'rip !kick 5 x',
])
async def test_player_text_cannot_run_server_commands(
    server: FakeRoRServer,
    command: str
) -> None:
    name = '!kick 5 x'

    async with connected(make_client(server)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player(name).pack(), 8)
        )
        await server.send(Frame(MessageType.CHAT, f'>{command}'.encode(), 8))

        # The server runs a message as a command if it starts with "!".
        reply = await server.receive(MessageType.CHAT)
        assert name.encode() in reply.payload
        assert not reply.payload.startswith(b'!')


async def test_split_reply_cannot_run_server_commands(
    server: FakeRoRServer
) -> None:
    player = make_player('x\n!kick 5 x')
    # The player's color, because the name comes first.
    color = player.user_color

    async with connected(make_client(server)):
        await server.send(Frame(MessageType.USER_INFO, player.pack(), 8))
        await server.send(Frame(MessageType.CHAT, b'>brb', 8))

        for expected in (
            f'{color}x',
            f'| {color}!kick 5 x{Color.WHITE} will brb!',
        ):
            reply = await server.receive(MessageType.CHAT)
            assert reply.payload.decode() == expected


async def test_longest_invalid_command(server: FakeRoRServer) -> None:
    # The longest payload that the real server passes on.
    line = '>help ' + 'x' + 'é' * 4084
    assert len(line.encode()) == RORNET_MAX_PAYLOAD_LENGTH

    async with connected(make_client(server)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player().pack(), 8)
        )
        await server.send(Frame(MessageType.CHAT, line.encode(), 8))

        reply = await server.receive(MessageType.CHAT)
        text = reply.payload.decode()
        assert text == 'Invalid command: x' + 'é' * 118


@pytest.mark.parametrize(('bot_auth', 'prefix'), [
    (AuthStatus.NONE, b''),
    (AuthStatus.RANKED | AuthStatus.BOT, b''),
    (AuthStatus.MOD, b'!say 8 '),
    (AuthStatus.ADMIN | AuthStatus.RANKED, b'!say 8 '),
])
async def test_errors_are_private_if_the_bot_is_staff(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    bot_auth: AuthStatus,
    prefix: bytes
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)
    server.bot_auth = bot_auth

    async with connected(make_client(server)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player().pack(), 8)
        )
        for command, expected in (
            (b'>ping', b'pong'),
            (b'>ping 1', prefix + b'Usage: >ping'),
            (b'>help !kick', prefix + b'Invalid command: !kick'),
            (b'>record start', prefix + b'You do not have permission to do '
                b'that'),
        ):
            await server.send(Frame(MessageType.CHAT, command, 8))
            reply = await server.receive(MessageType.CHAT)
            assert reply.payload == expected


@pytest.mark.parametrize(('bot_auth', 'expected'), [
    (AuthStatus.MOD, b'!kick 8 He asked for it... literally!'),
    (AuthStatus.ADMIN, b'!kick 8 He asked for it... literally!'),
    (
        AuthStatus.NONE,
        (
            b"I can't kick you, because I'm not a moderator or admin "
            b'here'
        )
    ),
])
async def test_kickme(
    server: FakeRoRServer,
    bot_auth: AuthStatus,
    expected: bytes
) -> None:
    server.bot_auth = bot_auth

    async with connected(make_client(server)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player().pack(), 8)
        )
        assert await ask(server, 8, b'>kickme') == expected


@pytest.mark.parametrize(('before', 'after'), [
    pytest.param(AuthStatus.NONE, AuthStatus.MOD, id='gained'),
    pytest.param(AuthStatus.MOD, AuthStatus.NONE, id='lost'),
])
async def test_replies_follow_the_bots_rights(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    before: AuthStatus,
    after: AuthStatus
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)
    server.bot_auth = before

    async with connected(make_client(server)):
        await server.send(
            Frame(MessageType.USER_INFO, make_player().pack(), 8)
        )
        for auth in (before, after):
            server.bot_auth = auth
            await server.send(server.make_bot_info())

            error = await ask(server, 8, b'>ping 1')
            kick = await ask(server, 8, b'>kickme')
            is_staff = auth is AuthStatus.MOD
            assert error.startswith(b'!say 8 ') is is_staff
            assert kick.startswith(b'!kick 8 ') is is_staff


async def test_cooldown_ends_when_the_player_leaves(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 60)
    join = Frame(MessageType.USER_INFO, make_player().pack(), 8)
    ping = Frame(MessageType.CHAT, b'>ping', 8)
    server.bot_auth = AuthStatus.MOD

    async with connected(make_client(server)):
        await server.send(join)
        for expected in (b'pong', b'!say 8 Slow down! '):
            await server.send(ping)
            reply = await server.receive(MessageType.CHAT)
            assert reply.payload.startswith(expected)

        # Reusing the uid shows that the bot dropped the old state.
        await server.send(Frame(MessageType.USER_LEAVE, b'bye', 8))
        await server.send(join)
        await server.send(ping)

        reply = await server.receive(MessageType.CHAT)
        assert reply.payload == b'pong'


@pytest.fixture
def interval(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Ends each second of a countdown when it's set, without waiting"""
    event = asyncio.Event()
    sleep = asyncio.sleep

    async def wait(delay: float) -> None:
        task = asyncio.current_task()
        assert task is not None
        # The heartbeat also sleeps for a second. Without a wait, it would
        # keep the event loop busy.
        if delay == 1 and task.get_name() != 'heartbeat_loop':
            await event.wait()
        else:
            await sleep(delay)

    monkeypatch.setattr(asyncio, 'sleep', wait)
    return event


async def start_countdown(server: FakeRoRServer) -> None:
    """Join as player 8 and a moderator with user id 9, and start a
    countdown as the player"""
    moderator = make_player('mod', AuthStatus.MOD)
    moderator.unique_id = 9
    await server.send(Frame(MessageType.USER_INFO, make_player().pack(), 8))
    await server.send(Frame(MessageType.USER_INFO, moderator.pack(), 9))
    await server.send(Frame(MessageType.CHAT, b'>countdown 2', 8))
    for expected in (b' started a 2 second countdown!', b'\t2'):
        reply = await server.receive(MessageType.CHAT)
        assert reply.payload.endswith(expected)


async def ask(server: FakeRoRServer, uid: int, command: bytes) -> bytes:
    """Send a command and get the next message from the bot"""
    await server.send(Frame(MessageType.CHAT, command, uid))
    return (await server.receive(MessageType.CHAT)).payload


async def test_one_countdown_at_a_time(
    server: FakeRoRServer,
    interval: asyncio.Event
) -> None:
    refusal = b'A countdown is already running'

    async with connected(make_client(server)):
        await start_countdown(server)
        assert await ask(server, 9, b'>countdown 2') == refusal
        # Other commands still work.
        assert await ask(server, 9, b'>ping') == b'pong'

        interval.set()
        for expected in (b'\t1', b'\tGO!!!'):
            reply = await server.receive(MessageType.CHAT)
            assert reply.payload.endswith(expected)

        reply_text = await ask(server, 9, b'>countdown 1')
        assert reply_text.endswith(b' started a 1 second countdown!')


async def test_cancel_countdown(
    server: FakeRoRServer,
    interval: asyncio.Event,
    caplog: pytest.LogCaptureFixture
) -> None:
    async with connected(make_client(server)):
        await start_countdown(server)
        assert await ask(server, 9, b'>cancelcountdown') == (
            b'Countdown canceled'
        )
        interval.set()

        # Any message that the countdown still sent would come first.
        assert await ask(server, 9, b'>ping') == b'pong'
        reply_text = await ask(server, 9, b'>countdown 1')
        assert reply_text.endswith(b' started a 1 second countdown!')
    assert get_errors(caplog) == []


@pytest.mark.parametrize('is_dropped', [True, False], ids=['drop', 'stop'])
@pytest.mark.usefixtures('interval')
async def test_countdown_ends_with_the_connection(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    is_dropped: bool
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)
    client = make_client(server)

    async def run() -> None:
        async with connected(client):
            await start_countdown(server)
            if is_dropped:
                assert server._writer is not None
                server._writer.close()
                await asyncio.Event().wait()

    if is_dropped:
        with pytest.raises(ExceptionGroup):
            await run()
        (error,) = get_errors(caplog)
        assert 'Server closed the connection' in error
    else:
        await run()
        assert get_errors(caplog) == []

    assert client.server._event_emitter.complete

    # The client can connect again and start a new one.
    async with connected(client):
        await start_countdown(server)


async def test_countdown_error_is_logged(
    server: FakeRoRServer,
    interval: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    async with connected(make_client(server)) as client:
        await start_countdown(server)
        with monkeypatch.context() as patch:
            patch.setattr(
                client.server,
                'send_chat',
                AsyncMock(side_effect=[RuntimeError('broken'), None])
            )
            interval.set()
            await client.server._event_emitter.wait_for_complete()

        (error,) = get_errors(caplog)
        assert error.startswith("[CMD] Error in cmd='countdown'")
        reply_text = await ask(server, 9, b'>countdown 1')
        assert reply_text.endswith(b' started a 1 second countdown!')
