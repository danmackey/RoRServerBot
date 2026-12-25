import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from tests.integration.fake_server import FakeRoRServer, Frame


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


@pytest.mark.parametrize('has_joined', [False, True])
async def test_rejection_exits_with_error(
    config_server: FakeRoRServer,
    tmp_path: Path,
    has_joined: bool
) -> None:
    rejection = Frame(MessageType.NO_RANK)
    if not has_joined:
        config_server.user_info_reply = rejection

    (tmp_path / 'blacklist.json').write_text('[]')
    # JSON is also valid YAML.
    (tmp_path / 'config.yaml').write_text(json.dumps({
        'truck_blacklist': 'blacklist.json',
        'recordings_folder': 'recordings',
        'log_folder': 'logs',
        'console_style': 'basic',
        'log_file_type': 'log',
        'ror_clients': [{
            'id': 'test',
            'enabled': True,
            'server': {
                'host': config_server.host,
                'port': config_server.port,
            },
            'user': {},
            'discord_channel_id': 0,
        }],
    }))

    process = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'ror_server_bot',
        cwd=tmp_path,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with asyncio.timeout(30):
            if has_joined:
                # The bot sends this only after the handshake.
                await config_server.receive(MessageType.STREAM_DATA)
                await config_server.send(rejection)
            output, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

    # Any other crash would exit with an error too, so check the reason.
    (log_file,) = (tmp_path / 'logs').iterdir()
    for text in (output.decode(), log_file.read_text()):
        (error,) = (line for line in text.splitlines() if '| ERROR |' in line)
        assert error.endswith(': Server requires a ranked user token')
    assert process.returncode == 1
