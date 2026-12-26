import asyncio
import contextlib
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path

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
    ActorStreamRegister,
    load_truck_names,
    UserInfo,
)
from ror_server_bot.ror_bot.user import Stream
from tests.integration.fake_server import (
    BOT_UID,
    connected,
    FakeRoRServer,
    Frame,
)

PLAYER_UID = 8
ACTOR_SID = 12


@pytest.fixture
async def config_server() -> AsyncIterator[FakeRoRServer]:
    """A fake RoR server on a port that the config accepts"""
    for port in range(12000, 13000):
        try:
            server = FakeRoRServer(port)
        except OSError:
            continue
        break
    else:
        pytest.fail('Every port from 12000 to 12999 is in use')

    await server.start()
    yield server
    await server.stop()


def write_config(folder: Path, server: FakeRoRServer) -> Path:
    """Write a config for the fake server, with every path in `folder`"""
    blacklist = folder / 'blacklist.json'
    blacklist.write_text('[]')
    path = folder / 'config.yaml'
    # JSON is also valid YAML.
    path.write_text(json.dumps({
        'truck_blacklist': str(blacklist),
        'recordings_folder': str(folder / 'recordings'),
        'log_folder': str(folder / 'logs'),
        'console_style': 'basic',
        'log_file_type': 'log',
        'ror_clients': [{
            'id': 'test',
            'enabled': True,
            'server': {'host': server.host, 'port': server.port},
            'user': {},
            'discord_channel_id': 0,
            'reconnection_interval': 0,
        }],
    }))
    return path


@contextlib.asynccontextmanager
async def bot_process(
    folder: Path
) -> AsyncIterator[asyncio.subprocess.Process]:
    """Run the bot with the config in a folder, and kill it at the end"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'ror_server_bot',
        cwd=folder,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with asyncio.timeout(30):
            yield process
    finally:
        if process.returncode is None:
            process.kill()
            # Also reads the output, which could fill the pipe.
            await process.communicate()


def get_error(text: str) -> str:
    """Get the only line that the bot logged at `ERROR`"""
    (error,) = (line for line in text.splitlines() if '| ERROR |' in line)
    return error


@pytest.mark.parametrize('has_joined', [False, True])
async def test_rejection_is_logged_before_exit(
    config_server: FakeRoRServer,
    tmp_path: Path,
    *,
    has_joined: bool
) -> None:
    frame = Frame(MessageType.NO_RANK)
    if not has_joined:
        config_server.user_info_reply = frame

    write_config(tmp_path, config_server)

    async with bot_process(tmp_path) as process:
        if has_joined:
            # The bot sends this only after the handshake.
            await config_server.receive(MessageType.STREAM_DATA)
            await config_server.send(frame)
        output, _ = await process.communicate()

    # Any other crash would exit with an error too, so check the reason.
    (log_file,) = (tmp_path / 'logs').iterdir()
    for text in (output.decode(), log_file.read_text(encoding='utf-8')):
        assert get_error(text).endswith(
            f'Rejected by {config_server.host}:{config_server.port}: '
            'Server requires a ranked user token'
        )
    assert process.returncode == 1


async def test_reconnects_after_a_kick(
    config_server: FakeRoRServer,
    tmp_path: Path
) -> None:
    write_config(tmp_path, config_server)

    async with bot_process(tmp_path) as process:
        await config_server.receive(MessageType.STREAM_DATA)
        await config_server.send(Frame(
            MessageType.USER_LEAVE,
            '\u043f\u043e\u043a\u0430'.encode(),
            BOT_UID
        ))
        await config_server.receive(MessageType.HELLO)
        async with asyncio.timeout(20):
            await config_server._received[MessageType.HELLO].get()
        assert process.returncode is None

    (log_file,) = (tmp_path / 'logs').iterdir()
    assert get_error(log_file.read_text(encoding='utf-8')).endswith(
        f'Connection to {config_server.host}:{config_server.port} ended: '
        'ConnectionError("Disconnected from the server: '
        r"'\u043f\u043e\u043a\u0430'"
        '")'
    )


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
    client = RoRClient(client_config)
    streams: asyncio.Queue[Stream] = asyncio.Queue()
    client.server.on(
        StreamRegisterEvent,
        lambda event: streams.put_nowait(event.stream)
    )

    player = UserInfo(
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
            Frame(MessageType.USER_INFO, player.pack(), PLAYER_UID)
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
