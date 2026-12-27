import asyncio
import json
import signal
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from ror_server_bot.__main__ import _run, main
from ror_server_bot.log.logger import LOG_FILE_NAME


@pytest.fixture(autouse=True)
def _in_empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start in a new folder, without the arguments of pytest"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('sys.argv', ['ror-server-bot'])


def test_invalid_config_lists_every_problem(
    capsys: pytest.CaptureFixture[str]
) -> None:
    client: dict[str, Any] = {
        'id': 'test',
        'server': {'host': 'http://localhost', 'password': 987654},
        'user': {'language': 'English (US)'},
    }
    # JSON is also valid YAML.
    Path('config.yaml').write_text(json.dumps({'ror_clients': [client]}))

    assert main() == 2

    output = capsys.readouterr()
    assert output.out == ''
    assert output.err.splitlines() == [
        'Could not load config.yaml:',
        '  ror_clients.0.enabled: Field required',
        (
            '  ror_clients.0.server.host: Expected a hostname or an IPv4 '
            'address, without a port or "http://"'
        ),
        '  ror_clients.0.server.password: Input should be a valid string',
        (
            '  ror_clients.0.user.language: Expected a language code such as '
            'en_US, with at most 9 characters'
        ),
    ]
    # Nothing starts, so nothing is created either.
    assert [path.name for path in Path().iterdir()] == ['config.yaml']


def test_long_name_and_missing_host(
    capsys: pytest.CaptureFixture[str]
) -> None:
    clients: list[dict[str, Any]] = [
        {'server': {'host': 'localhost'}, 'user': {}},
        {
            'server': {'host': 'localhost'},
            'user': {'name': 'The friendly neighbourhood announcement bot'},
        },
        {'server': {}, 'user': {}},
    ]
    Path('config.yaml').write_text(json.dumps({'ror_clients': [
        {'id': f'test-{number}', 'enabled': True, **client}
        for number, client in enumerate(clients)
    ]}))

    assert main() == 2

    assert capsys.readouterr().err.splitlines() == [
        'Could not load config.yaml:',
        (
            '  ror_clients.1.user.name: The name must have at most 39 bytes '
            'in UTF-8, where a character other than an ASCII one takes at '
            'least 2'
        ),
        '  ror_clients.2.server.host: Field required',
    ]
    assert [path.name for path in Path().iterdir()] == ['config.yaml']


def test_every_client_disabled(capsys: pytest.CaptureFixture[str]) -> None:
    client = {
        'id': 'test',
        'enabled': False,
        'server': {'host': 'localhost'},
        'user': {},
    }
    Path('config.yaml').write_text(json.dumps({'ror_clients': [client]}))

    assert main() == 2

    assert capsys.readouterr().err.splitlines() == [
        'Could not load config.yaml:',
        (
            '  ror_clients: Every client is disabled. Set "enabled: true" for '
            'at least one'
        ),
    ]
    assert [path.name for path in Path().iterdir()] == ['config.yaml']


@pytest.mark.parametrize(('name', 'content', 'expected'), [
    pytest.param('config.yaml', None, 'No such file', id='missing'),
    pytest.param('config.xml', b'', 'Unsupported config file', id='suffix'),
    pytest.param('config.yaml', b'', 'valid dictionary', id='empty'),
    pytest.param('config.yaml', b'a: "b', 'at line 1', id='syntax'),
    pytest.param('config.yaml', b'a: \x01', 'not valid YAML', id='control'),
    pytest.param('config.yaml', b'a: 2026-13-01', 'not valid YAML', id='date'),
    pytest.param('config.yaml', b'\xff\xfea\0', "'utf-8' codec", id='utf-16'),
    pytest.param('config.json', b'{', 'Invalid JSON', id='json'),
])
def test_unreadable_config(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    content: bytes | None,
    expected: str
) -> None:
    if content is not None:
        Path(name).write_bytes(content)
    monkeypatch.setattr('sys.argv', ['ror-server-bot', '--config', name])

    assert main() == 2

    title, problem = capsys.readouterr().err.splitlines()
    assert title == f'Could not load {name}:'
    assert expected in problem


@pytest.mark.parametrize(('field', 'blocked'), [
    pytest.param('log_folder', 'data', id='log-folder'),
    pytest.param('log_folder', f'data/{LOG_FILE_NAME}', id='log-file'),
    pytest.param('recordings_folder', 'data', id='recordings-folder'),
])
def test_unusable_folder(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    field: str,
    blocked: str
) -> None:
    path = Path(blocked).absolute()
    if path.suffix:
        # A folder where the file should be.
        path.mkdir(parents=True)
    else:
        path.write_text('')
    if field != 'log_folder':
        # It would change the loggers of the other tests.
        monkeypatch.setattr(
            'ror_server_bot.__main__.configure_logging',
            lambda **_: None
        )
    client = {'id': 'test', 'enabled': True, 'server': {'host': 'localhost'}}
    Path('config.yaml').write_text(json.dumps({
        field: 'data',
        'ror_clients': [client | {'user': {}}],
    }))

    assert main() == 2

    title, problem = capsys.readouterr().err.splitlines()
    assert title == 'Could not load config.yaml:'
    assert problem.startswith(f'  {field}: ')
    # The reason of the system, which names the path.
    assert repr(str(path)) in problem


@pytest.mark.parametrize('field', ['log_folder', 'recordings_folder'])
def test_invalid_folder_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    field: str
) -> None:
    if field != 'log_folder':
        # It would change the loggers of the other tests.
        monkeypatch.setattr(
            'ror_server_bot.__main__.configure_logging',
            lambda **_: None
        )
    client = {'id': 'test', 'enabled': True, 'server': {'host': 'localhost'}}
    Path('config.yaml').write_text(json.dumps({
        field: 'a\0b',
        'ror_clients': [client | {'user': {}}],
    }))

    assert main() == 2

    title, problem = capsys.readouterr().err.splitlines()
    assert title == 'Could not load config.yaml:'
    assert problem.startswith(f'  {field}: ')
    assert 'null character' in problem


class StubTask:
    """A supervisor or a bridge, which runs until it's cancelled"""

    def __init__(self, name: str, steps: list[str], *, ends: bool) -> None:
        self.name = name
        self.steps = steps
        self.ends = ends

    async def run(self) -> None:
        try:
            if not self.ends:
                await asyncio.get_running_loop().create_future()
        finally:
            await asyncio.sleep(0)
            self.steps.append(self.name)


@pytest.fixture
def _signal_handlers() -> Iterator[None]:
    """Restore the signal handlers that the bot replaces"""
    handlers = {
        number: signal.getsignal(number)
        for number in signal.valid_signals()
    }
    yield
    for number, handler in handlers.items():
        if signal.getsignal(number) != handler:
            signal.signal(number, handler)


@pytest.mark.usefixtures('_signal_handlers')
@pytest.mark.parametrize(('client_ends', 'bridge_ends', 'expected'), [
    pytest.param(True, False, ['client', 'bridge'], id='clients-stop'),
    pytest.param(False, False, ['client', 'bridge'], id='request'),
    pytest.param(False, True, ['bridge', 'client'], id='bridge-stops'),
])
async def test_bridge_ends_after_the_clients(
    *,
    client_ends: bool,
    bridge_ends: bool,
    expected: list[str]
) -> None:
    steps: list[str] = []
    client: Any = StubTask('client', steps, ends=client_ends)
    bridge: Any = StubTask('bridge', steps, ends=bridge_ends)

    async with asyncio.timeout(5):
        task = asyncio.create_task(_run([client], bridge))
        if client_ends:
            await task
        else:
            await asyncio.wait([task], timeout=0.05)
            # The clients keep running without the bridge.
            assert not task.done()
            assert 'client' not in steps
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert steps == expected


@pytest.mark.parametrize('token', ['SECRET', ''])
def test_bridge_needs_a_token(
    monkeypatch: pytest.MonkeyPatch,
    token: str
) -> None:
    runs = []

    async def run(supervisors: list[Any], bridge: Any) -> None:
        runs.append((supervisors, bridge))

    bridge_type = MagicMock()
    module = 'ror_server_bot.__main__'
    monkeypatch.setattr(f'{module}._run', run)
    monkeypatch.setattr(f'{module}.DiscordBridge', bridge_type)
    # It would change the loggers of the other tests.
    monkeypatch.setattr(f'{module}.configure_logging', lambda **_: None)
    Path('config.yaml').write_text(json.dumps({
        'discord_client_token': token,
        'discord_guild_id': 100,
        'ror_clients': [
            {
                'id': f'test-{number}',
                'enabled': channel_id != 202,
                'server': {'host': 'localhost'},
                'user': {},
                'discord_channel_id': channel_id,
            }
            for number, channel_id in enumerate([200, None, 201, 202])
        ],
    }))

    assert main() == 1

    ((supervisors, bridge),) = runs
    assert len(supervisors) == 3
    if token:
        bridge_type.assert_called_once_with(
            'SECRET',
            100,
            {200: supervisors[0], 201: supervisors[2]}
        )
        assert bridge is bridge_type.return_value
    else:
        bridge_type.assert_not_called()
        assert bridge is None
