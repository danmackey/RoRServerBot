import asyncio
import contextlib
import json
import shutil
import signal
import struct
import subprocess
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from ror_server_bot.config import parse_file
from ror_server_bot.ror_bot import RoRClient
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    ActorType,
    AuthStatus,
    MessageType,
    StreamType,
)
from ror_server_bot.ror_bot.events import StreamRegisterEvent
from ror_server_bot.ror_bot.models import (
    ActorStreamData,
    ActorStreamRegister,
    CharacterStreamRegister,
    load_truck_names,
    UserInfo,
)
from ror_server_bot.ror_bot.ror_connection import hash_secret
from ror_server_bot.ror_bot.stream_recorder import Recording
from ror_server_bot.ror_bot.user import Stream
from tests.integration.fake_server import (
    BOT_UID,
    connected,
    FakeRoRServer,
    Frame,
)
from tests.integration.helpers import ask

# mypy narrows the platform only in a statement.
if sys.platform == 'win32':
    # A signal on Windows goes to the whole group.
    CREATION_FLAGS = subprocess.CREATE_NEW_PROCESS_GROUP
    # Windows can only send Control+C to a whole console, which would stop
    # the tests too. Control+Break takes the same path as SIGTERM.
    STOP_SIGNALS = [signal.CTRL_BREAK_EVENT]
else:
    CREATION_FLAGS = 0
    STOP_SIGNALS = [signal.SIGINT, signal.SIGTERM]

MODULE = (sys.executable, '-X', 'dev', '-m', 'ror_server_bot')
# A DNS server that never answers, for every name that ends in `.invalid`.
BLOCKED_LOOKUP = '''
import socket, sys, threading
from ror_server_bot.__main__ import main

getaddrinfo = socket.getaddrinfo

def block(host, *args, **kwargs):
    if not str(host).endswith('.invalid'):
        return getaddrinfo(host, *args, **kwargs)
    print('Lookup started', flush=True)
    threading.Event().wait()

socket.getaddrinfo = block
sys.exit(main())
'''
COMMAND = shutil.which('ror-server-bot', path=Path(sys.executable).parent)

# These only end a test that hangs. The bot starts in about a second, but that
# can take more than ten times as long when every core is busy.
START_TIMEOUT = 60.0
PROCESS_TIMEOUT = 120.0
EXIT_TIMEOUT = 30.0
KILL_TIMEOUT = 30.0

PLAYER_UID = 8
CHARACTER_SID = 11
ACTOR_SID = 12

PLAYER = UserInfo(
    unique_id=PLAYER_UID,
    auth_status=AuthStatus.NONE,
    username='player',
    user_token='',
    server_password='',
    language='en-US',
    client_name='RoR',
    client_version='2022.12',
    client_guid='',
    session_type='normal',
    session_options='',
)


def reserve_server() -> FakeRoRServer:
    """A fake RoR server on a port that the config accepts

    It refuses connections until it is started.
    """
    for port in range(12000, 13000):
        try:
            return FakeRoRServer(port)
        except OSError:
            continue
    pytest.fail('Every port from 12000 to 12999 is in use')


@pytest.fixture
async def config_server() -> AsyncIterator[FakeRoRServer]:
    """A fake RoR server on a port that the config accepts"""
    server = reserve_server()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def other_server() -> AsyncIterator[FakeRoRServer]:
    """A second one, which refuses connections until it is started"""
    server = reserve_server()
    yield server
    await server.stop()


def write_config(
    folder: Path,
    *servers: FakeRoRServer,
    tries: int = 1,
    disabled: Sequence[FakeRoRServer] = (),
    user: dict[str, Any] | None = None,
    **fields: Any
) -> Path:
    """Write a config for the fake servers, with every path in `folder`

    By default, the bot ends with the first connection.
    """
    blacklist = folder / 'blacklist.json'
    blacklist.write_text('[]')
    path = folder / 'config.yaml'
    # JSON is also valid YAML.
    path.write_text(json.dumps({
        'truck_blacklist': str(blacklist),
        'recordings_folder': str(folder / 'recordings'),
        'log_folder': str(folder / 'logs'),
        'console_style': 'basic',
        'ror_clients': [{
            'id': f'test-{number}',
            'enabled': server not in disabled,
            'server': {'host': server.host, 'port': server.port},
            'user': user or {},
            'discord_channel_id': 0,
            'reconnection_interval': 0,
            'reconnection_tries': tries,
        } for number, server in enumerate(servers)],
        **fields,
    }))
    return path


@contextlib.asynccontextmanager
async def bot_process(
    folder: Path,
    command: Sequence[str] = MODULE
) -> AsyncIterator[asyncio.subprocess.Process]:
    """Run the bot as a process, and kill it if it's still there at the end

    The block fails if it takes longer than `PROCESS_TIMEOUT`.

    :param folder: The folder to start in.
    :param command: The command that starts the bot.
    :return: The process, whose output is in `stdout`.
    """
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=folder,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=CREATION_FLAGS,
    )
    try:
        async with asyncio.timeout(PROCESS_TIMEOUT):
            yield process
    finally:
        if process.returncode is None:
            process.kill()
            async with asyncio.timeout(KILL_TIMEOUT):
                # `wait` would hang if the bot left a lot of output unread.
                await process.communicate()


async def wait_until_joined(server: FakeRoRServer) -> None:
    """Wait until a bot that runs as a process has joined the server

    This includes the time that the process takes to start.
    """
    # The bot sends this only after the handshake.
    await server.receive(
        MessageType.STREAM_DATA_DISCARDABLE,
        limit=START_TIMEOUT
    )


async def run_bot(
    folder: Path,
    server: FakeRoRServer,
    *frames: Frame,
    command: Sequence[str] = MODULE
) -> tuple[int | None, str]:
    """Run the bot as a process until it ends

    :param folder: The folder to start in.
    :param server: The server that the bot connects to.
    :param frames: What to send to the bot after the handshake.
    :param command: The command that starts the bot.
    :return: The exit code and the output.
    """
    async with bot_process(folder, command) as process:
        if frames:
            await wait_until_joined(server)
            for frame in frames:
                await server.send(frame)
        output, _ = await process.communicate()
    return process.returncode, output.decode()


@pytest.mark.parametrize(('frame', 'has_joined', 'expected'), [
    pytest.param(
        Frame(MessageType.NO_RANK),
        has_joined,
        'Rejected by {address}: Server requires a ranked user token',
        id=f'rejected-{case}'
    )
    for case, has_joined in (('joining', False), ('joined', True))
] + [
    pytest.param(
        Frame(
            MessageType.USER_LEAVE,
            '\u043f\u043e\u043a\u0430'.encode(),
            BOT_UID
        ),
        True,
        'Connection to {address} ended: '
        'ConnectionError("Disconnected from the server: '
        r"'\u043f\u043e\u043a\u0430'"
        '")',
        id='kicked'
    ),
])
async def test_reason_is_logged_before_exit(
    config_server: FakeRoRServer,
    tmp_path: Path,
    *,
    frame: Frame,
    has_joined: bool,
    expected: str
) -> None:
    if not has_joined:
        config_server.user_info_reply = frame

    write_config(tmp_path, config_server)

    returncode, output = await run_bot(
        tmp_path,
        config_server,
        *([frame] if has_joined else [])
    )

    # Any other crash would exit with an error too, so check the reason.
    address = f'{config_server.host}:{config_server.port}'
    (log_file,) = (tmp_path / 'logs').iterdir()
    for text in (output, log_file.read_text(encoding='utf-8')):
        error, *others = (
            line for line in text.splitlines() if '| ERROR |' in line
        )
        assert error.endswith(expected.format(address=address))
        # A rejection says enough, but giving up is an error of its own.
        assert len(others) == (frame.type == MessageType.USER_LEAVE)
    assert returncode == 1


async def test_reconnects_after_a_kick(
    config_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    write_config(tmp_path, config_server, tries=2)

    async with asyncio.TaskGroup() as tg:
        bot = tg.create_task(run_bot(
            tmp_path,
            config_server,
            Frame(MessageType.USER_LEAVE, b'kicked', BOT_UID)
        ))
        await config_server.receive(MessageType.HELLO, limit=START_TIMEOUT)
        # The server has already answered the first one.
        config_server.hello_reply = Frame(MessageType.BANNED)

    returncode, output = bot.result()
    assert "Disconnected from the server: 'kicked'" in output
    assert 'RoR Client is banned' in output
    assert returncode == 1


async def test_unreachable_server_does_not_affect_the_other(
    config_server: FakeRoRServer,
    other_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    write_config(tmp_path, other_server, config_server, tries=0)

    async with bot_process(tmp_path) as process:
        assert process.stdout is not None
        async for line in process.stdout:
            if b'Could not connect' in line:
                break
        await wait_until_joined(config_server)
        await config_server.send(
            Frame(MessageType.USER_INFO, PLAYER.pack(), PLAYER_UID)
        )
        assert await ask(config_server, PLAYER_UID, b'-ping') == b'pong'
        assert process.returncode is None


async def test_disabled_client_is_not_started(
    config_server: FakeRoRServer,
    other_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    await other_server.start()
    write_config(
        tmp_path,
        other_server,
        config_server,
        disabled=[other_server]
    )

    returncode, output = await run_bot(
        tmp_path,
        config_server,
        Frame(MessageType.USER_LEAVE, b'bye', BOT_UID)
    )

    assert "Skipping 'test-0', which is disabled" in output
    assert f'Connecting to {config_server.host}:{config_server.port}' in output
    assert f'{other_server.host}:{other_server.port}' not in output
    assert other_server._received[MessageType.HELLO].empty()
    assert returncode == 1


@pytest.mark.parametrize(('user', 'expected'), [
    pytest.param({}, 'en_US', id='default'),
    pytest.param({'language': 'de_DE'}, 'de_DE', id='configured'),
])
async def test_language_reaches_the_server(
    config_server: FakeRoRServer,
    tmp_path: Path,
    user: dict[str, Any],
    expected: str
) -> None:
    write_config(tmp_path, config_server, user=user)
    config_server.user_info_reply = Frame(MessageType.NO_RANK)

    await run_bot(tmp_path, config_server)

    sent = UserInfo.from_bytes(
        (await config_server.receive(MessageType.USER_INFO)).payload
    )
    assert sent.language == expected
    assert (sent.client_name, sent.client_version) == ('bot', '2022.12')


@pytest.mark.parametrize('stop_signal', STOP_SIGNALS)
async def test_signal_leaves_every_server(
    config_server: FakeRoRServer,
    other_server: FakeRoRServer,
    tmp_path: Path,
    stop_signal: signal.Signals
) -> None:
    servers = (config_server, other_server)
    await other_server.start()
    write_config(tmp_path, *servers, tries=0)

    async with bot_process(tmp_path) as process:
        for server in servers:
            await wait_until_joined(server)
        process.send_signal(stop_signal)
        async with asyncio.timeout(EXIT_TIMEOUT):
            output, _ = await process.communicate()
        for server in servers:
            await server.receive(MessageType.USER_LEAVE)

    text = output.decode()
    assert text.count('Disconnecting from') == len(servers)
    for problem in ('Traceback', 'was destroyed', '| ERROR |', 'Warning:'):
        assert problem not in text
    assert process.returncode == 0


@pytest.mark.parametrize('stop_signal', STOP_SIGNALS)
async def test_signal_during_a_blocked_lookup(
    config_server: FakeRoRServer,
    other_server: FakeRoRServer,
    tmp_path: Path,
    stop_signal: signal.Signals
) -> None:
    other_server.host = 'blocked.invalid'
    write_config(tmp_path, config_server, other_server, tries=0)

    async with bot_process(
        tmp_path,
        (sys.executable, '-X', 'dev', '-c', BLOCKED_LOOKUP)
    ) as process:
        assert process.stdout is not None
        async for line in process.stdout:
            if b'Lookup started' in line:
                break
        await wait_until_joined(config_server)
        process.send_signal(stop_signal)
        # The lookup never ends, so an exit that waits for it fails here.
        async with asyncio.timeout(EXIT_TIMEOUT):
            output, _ = await process.communicate()
        await config_server.receive(MessageType.USER_LEAVE)

    text = output.decode()
    for problem in (
        'Traceback',
        'was destroyed',
        '| ERROR |',
        '| WARNING |',
        'Warning:',
    ):
        assert problem not in text
    assert process.returncode == 0


@pytest.mark.parametrize(('fields', 'has_packet_lines'), [
    pytest.param({}, False, id='default'),
    pytest.param({'file_log_level': 'DEBUG'}, True, id='debug'),
])
async def test_stream_data_in_log_file(
    config_server: FakeRoRServer,
    tmp_path: Path,
    *,
    fields: dict[str, Any],
    has_packet_lines: bool
) -> None:
    write_config(tmp_path, config_server, **fields)
    character = CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=1,
        origin_source_id=PLAYER_UID,
        origin_stream_id=CHARACTER_SID,
        name='default',
        reg_data=b'',
    )
    position = struct.pack('<i3fff10s', 1, 1.0, 0.0, 0.0, 0.75, 0.0, b'Walk')
    packets = 200

    await run_bot(
        tmp_path,
        config_server,
        Frame(MessageType.USER_INFO, PLAYER.pack(), PLAYER_UID),
        Frame(
            MessageType.STREAM_REGISTER,
            character.pack(),
            PLAYER_UID,
            CHARACTER_SID
        ),
        *[
            Frame(
                MessageType.STREAM_DATA,
                position,
                PLAYER_UID,
                CHARACTER_SID
            )
        ] * packets,
        Frame(MessageType.USER_LEAVE, b'bye', BOT_UID),
    )

    (log_file,) = (tmp_path / 'logs').iterdir()
    text = log_file.read_text(encoding='utf-8')
    # The bot got to the end, so it read every packet before it.
    assert 'Disconnected with reason' in text
    assert f'uid={PLAYER_UID} registered a new' in text
    assert ('| DEBUG |' in text) is has_packet_lines
    assert (len(text.splitlines()) > packets) is has_packet_lines


async def test_log_file_limits_come_from_config(
    config_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    write_config(
        tmp_path,
        config_server,
        log_file_max_bytes=300,
        log_file_backup_count=2
    )
    await run_bot(
        tmp_path,
        config_server,
        Frame(MessageType.USER_LEAVE, b'bye', BOT_UID)
    )

    assert {file.name for file in (tmp_path / 'logs').iterdir()} == {
        'ror_server_bot.log',
        'ror_server_bot.log.1',
        'ror_server_bot.log.2',
    }


async def test_secrets_reach_only_the_server(
    config_server: FakeRoRServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(
        tmp_path,
        config_server,
        console_log_level='DEBUG',
        file_log_level='DEBUG'
    )
    (tmp_path / '.env').write_text('ROR_BOT_CLIENT_TEST_0_PASSWORD=made-up-1')
    monkeypatch.setenv('ROR_BOT_CLIENT_TEST_0_TOKEN', 'made-up-2')
    config_server.user_info_reply = Frame(MessageType.NO_RANK)

    _, output = await run_bot(tmp_path, config_server)

    sent = UserInfo.from_bytes(
        (await config_server.receive(MessageType.USER_INFO)).payload
    )
    assert sent.server_password == hash_secret('made-up-1')
    assert sent.user_token == hash_secret('made-up-2')

    (log_file,) = (tmp_path / 'logs').iterdir()
    for text in (output, log_file.read_text(encoding='utf-8')):
        assert '| DEBUG |' in text
        for secret in ('made-up-1', 'made-up-2'):
            assert secret not in text
            assert hash_secret(secret) not in text
    # Loading the config doesn't create this folder, so the start does.
    assert (tmp_path / 'recordings').is_dir()


async def test_saves_recordings_in_the_configured_folder(
    config_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    write_config(tmp_path, config_server, recordings_folder='my/tapes')
    player = PLAYER.model_copy(update={'auth_status': AuthStatus.MOD})
    register = ActorStreamRegister(
        type=StreamType.ACTOR,
        status=ActorStreamStatus.UNKNOWN,
        origin_source_id=PLAYER_UID,
        origin_stream_id=ACTOR_SID,
        name='agorao.truck',
        buffer_size=0,
        timestamp=0,
        skin='',
        section_config='',
    )

    async with bot_process(tmp_path):
        await wait_until_joined(config_server)
        for type_, payload in (
            (MessageType.USER_INFO, player.pack()),
            (MessageType.STREAM_REGISTER, register.pack()),
        ):
            await config_server.send(
                Frame(type_, payload, PLAYER_UID, ACTOR_SID)
            )
        await ask(
            config_server,
            PLAYER_UID,
            f'-record start {ACTOR_SID}'.encode()
        )
        await config_server.send(Frame(
            MessageType.STREAM_DATA,
            bytes(ActorStreamData.calc_size()),
            PLAYER_UID,
            ACTOR_SID
        ))
        await ask(
            config_server,
            PLAYER_UID,
            f'-record stop {ACTOR_SID}'.encode()
        )

        folder = tmp_path / 'my' / 'tapes'
        (path,) = folder.iterdir()
        recording = Recording.load(folder, path.name)
        assert recording.stream.name == 'agorao.truck'
        assert len(recording.frames) == 1


async def test_command_starts_from_another_directory(
    config_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    folder = tmp_path / 'some' / 'other'
    folder.mkdir(parents=True)
    write_config(folder, config_server, log_folder='logs')
    config_server.user_info_reply = Frame(MessageType.NO_RANK)

    assert COMMAND is not None, 'Run `uv sync` to install the command'
    returncode, output = await run_bot(
        tmp_path,
        config_server,
        command=(COMMAND, '--config', 'some/other/config.yaml')
    )

    assert 'Rejected by' in output
    assert returncode == 1
    assert (folder / 'logs').is_dir()
    assert [path.name for path in tmp_path.iterdir()] == ['some']


async def test_starts_from_another_directory(
    config_server: FakeRoRServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_config(tmp_path, config_server)
    empty_folder = tmp_path / 'empty'
    empty_folder.mkdir()
    monkeypatch.chdir(empty_folder)
    load_truck_names.cache_clear()

    (client_config,) = parse_file(config_path).ror_clients
    client = RoRClient(client_config, tmp_path)
    streams: asyncio.Queue[Stream] = asyncio.Queue()
    client.server.on(
        StreamRegisterEvent,
        lambda event: streams.put_nowait(event.stream)
    )

    vehicle = ActorStreamRegister(
        type=StreamType.ACTOR,
        status=ActorStreamStatus.UNKNOWN,
        origin_source_id=PLAYER_UID,
        origin_stream_id=ACTOR_SID,
        name='agorao.truck',
        buffer_size=0,
        timestamp=0,
        skin='',
        section_config='',
    )
    async with connected(client):
        await config_server.send(
            Frame(MessageType.USER_INFO, PLAYER.pack(), PLAYER_UID)
        )
        await config_server.send(Frame(
            MessageType.STREAM_REGISTER,
            vehicle.pack(),
            PLAYER_UID,
            ACTOR_SID
        ))
        # The bot reads the truck list to register a vehicle.
        stream = await streams.get()
    assert stream.register == vehicle.model_copy(
        update={'status': ActorStreamStatus.SUCCESS}
    )
    assert stream.actor_type is ActorType.TRUCK
