import asyncio
import json
import struct
import sys
from collections.abc import AsyncIterator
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
    ActorStreamRegister,
    CharacterStreamRegister,
    load_truck_names,
    UserInfo,
)
from ror_server_bot.ror_bot.ror_connection import hash_secret
from ror_server_bot.ror_bot.user import Stream
from tests.integration.fake_server import (
    BOT_UID,
    connected,
    FakeRoRServer,
    Frame,
)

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


def write_config(
    folder: Path,
    server: FakeRoRServer,
    **fields: Any
) -> Path:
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
        'ror_clients': [{
            'id': 'test',
            'enabled': True,
            'server': {'host': server.host, 'port': server.port},
            'user': {},
            'discord_channel_id': 0,
        }],
        **fields,
    }))
    return path


async def run_bot(
    folder: Path,
    server: FakeRoRServer,
    *frames: Frame
) -> tuple[int | None, str]:
    """Run the bot as a process until it ends

    :param folder: The folder with the config.
    :param server: The server that the bot connects to.
    :param frames: What to send to the bot after the handshake.
    :return: The exit code and the output.
    """
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'ror_server_bot',
        cwd=folder,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with asyncio.timeout(30):
            if frames:
                # The bot sends this only after the handshake.
                await server.receive(MessageType.STREAM_DATA)
                for frame in frames:
                    await server.send(frame)
            output, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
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
        (error,) = (line for line in text.splitlines() if '| ERROR |' in line)
        assert error.endswith(expected.format(address=address))
    assert returncode == 1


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
    (tmp_path / '.env').write_text('ROR_BOT_CLIENT_TEST_PASSWORD=made-up-1')
    monkeypatch.setenv('ROR_BOT_CLIENT_TEST_TOKEN', 'made-up-2')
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
