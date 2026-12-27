import argparse
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools.ror_server import server

_PORT = 12345


@pytest.fixture(autouse=True)
def run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the tests away from the worktree's own server"""
    path = tmp_path / 'ror-server'
    monkeypatch.setattr(server, 'RUN_DIR', path)
    monkeypatch.setattr(server, 'PID_FILE', path / 'server.pid')
    monkeypatch.delenv('ROR_SERVER_EXE', raising=False)
    return path


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Replace what `start` does to the machine, and record the calls

    By default, every port is free and the server answers at once.
    """
    mock = Mock()
    mock.stop.return_value = True
    mock.port_is_free.return_value = True
    mock.say_hello.return_value = server.PROTOCOL
    for name in (
        'stop',
        'port_is_free',
        'start_container',
        'start_executable',
        'say_hello',
    ):
        monkeypatch.setattr(server, name, getattr(mock, name))
    return mock


def _args(**changes: object) -> argparse.Namespace:
    """Make the arguments of `start`"""
    values: dict[str, object] = {
        'port': _PORT,
        'password': None,
        'ranked_only': False,
        'max_clients': 16,
        'admin_token': None,
    }
    return argparse.Namespace(**values | changes)


def _called(steps: Mock) -> list[str]:
    """Get the names of the recorded calls, in order"""
    return [call[0] for call in steps.mock_calls]


def _write_server_cfg(run_dir: Path, text: str) -> None:
    run_dir.mkdir()
    (run_dir / 'server.cfg').write_text(text, encoding='utf-8')


@pytest.mark.parametrize('value', [
    'secret',
    'two words',
    '#;"',
    'pässword',
    'a' * 249,
])
def test_config_value_returns_a_safe_value_unchanged(value: str) -> None:
    assert server.config_value(value) == value


@pytest.mark.parametrize('value', [
    pytest.param('', id='empty'),
    pytest.param(' secret', id='leading space'),
    pytest.param('secret ', id='trailing space'),
    pytest.param('a=b', id='equals sign'),
    pytest.param('a\nb', id='line break'),
    pytest.param('a' * 250, id='250 bytes'),
    pytest.param('ä' * 125, id='250 bytes in 125 characters'),
])
def test_config_value_refuses_an_unsafe_value(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError, match='1 to 249 bytes'):
        server.config_value(value)


def test_own_port_without_a_config() -> None:
    assert server.own_port() is None


@pytest.mark.parametrize('text', [
    pytest.param('', id='empty'),
    pytest.param('slots = 16\n', id='no port'),
    pytest.param('port = \n', id='no value'),
    pytest.param('port = abc\n', id='text'),
    pytest.param('port = -1\n', id='negative'),
    pytest.param('port\n', id='only the key'),
    pytest.param('report = 12345\n', id='another key'),
])
def test_own_port_ignores_a_config_without_a_valid_port(
    run_dir: Path,
    text: str
) -> None:
    _write_server_cfg(run_dir, text)

    assert server.own_port() is None


def test_own_port_reads_the_config_that_the_script_writes() -> None:
    server.write_config(_args(), _PORT)

    assert server.own_port() == _PORT


def test_admin_token_is_written_in_the_form_that_the_bot_sends(
    run_dir: Path
) -> None:
    server.write_config(_args(admin_token='abc'), _PORT)  # noqa: S106

    # The SHA-1 example of FIPS 180.
    assert (run_dir / 'server.auth').read_text(encoding='utf-8') == (
        '1 A9993E364706816ABA3E25717850C26C9CD0D89D\n'
    )


def test_start_keeps_the_running_server_if_the_new_port_is_in_use(
    run_dir: Path,
    steps: Mock
) -> None:
    _write_server_cfg(run_dir, 'port = 12000\n')
    steps.port_is_free.return_value = False

    with pytest.raises(SystemExit, match='Port 12345 is in use'):
        server.start(_args())

    assert _called(steps) == ['port_is_free']
    assert server.own_port() == 12000


def test_start_replaces_the_server_on_its_own_port(
    run_dir: Path,
    steps: Mock
) -> None:
    _write_server_cfg(run_dir, f'port = {_PORT}\n')

    def stop() -> bool:
        steps.port_is_free.return_value = True
        return True

    # The running server holds the port until it stops.
    steps.port_is_free.return_value = False
    steps.stop.side_effect = stop

    server.start(_args())

    assert _called(steps) == [
        'stop', 'port_is_free', 'start_container', 'say_hello',
    ]


def test_start_checks_its_own_port_again_after_the_stop(
    run_dir: Path,
    steps: Mock
) -> None:
    """Another program may have taken the port of a server that isn't up"""
    _write_server_cfg(run_dir, f'port = {_PORT}\n')
    steps.port_is_free.return_value = False

    with pytest.raises(SystemExit, match='Port 12345 is in use'):
        server.start(_args())

    assert _called(steps) == ['stop', 'port_is_free']


def test_start_writes_the_config_between_the_stop_and_the_launch(
    run_dir: Path,
    steps: Mock
) -> None:
    _write_server_cfg(run_dir, 'port = 12000\n')

    def stop() -> bool:
        # Writing the config deletes the process id, which `stop` needs.
        assert server.own_port() == 12000
        return True

    def start_container(port: int) -> None:
        assert server.own_port() == port

    steps.stop.side_effect = stop
    steps.start_container.side_effect = start_container

    server.start(_args())

    assert _called(steps) == [
        'port_is_free', 'stop', 'port_is_free', 'start_container', 'say_hello',
    ]


def test_start_without_a_port_picks_a_free_one(
    monkeypatch: pytest.MonkeyPatch,
    steps: Mock
) -> None:
    monkeypatch.setattr(server, 'pick_port', lambda: 12999)

    server.start(_args(port=None))

    steps.start_container.assert_called_once_with(12999)


@pytest.mark.skipif(
    sys.platform != 'win32',
    reason='ROR_SERVER_EXE works only on Windows'
)
def test_start_launches_the_executable_instead_of_docker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    steps: Mock
) -> None:
    executable = tmp_path / 'rorserver.exe'
    executable.touch()
    monkeypatch.setenv('ROR_SERVER_EXE', str(executable))

    server.start(_args())

    steps.start_executable.assert_called_once_with(str(executable.resolve()))
    steps.start_container.assert_not_called()


def test_start_refuses_a_bad_executable_before_it_stops_the_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    steps: Mock
) -> None:
    monkeypatch.setenv('ROR_SERVER_EXE', str(tmp_path / 'missing.exe'))

    # The reason differs: on Linux, the variable isn't supported at all.
    with pytest.raises(SystemExit, match=r'^ROR_SERVER_EXE '):
        server.start(_args())

    assert _called(steps) == []


def test_start_stops_a_server_that_never_answers(
    monkeypatch: pytest.MonkeyPatch,
    steps: Mock
) -> None:
    monkeypatch.setattr(server, 'START_TIMEOUT_SEC', -1)
    steps.say_hello.return_value = None

    with pytest.raises(SystemExit, match='did not answer'):
        server.start(_args())

    assert _called(steps)[-2:] == ['say_hello', 'stop']


def test_start_stops_a_server_with_another_protocol(steps: Mock) -> None:
    steps.say_hello.return_value = b'RoRnet_2.44'

    with pytest.raises(SystemExit, match=r'got RoRnet_2\.44'):
        server.start(_args())

    assert _called(steps)[-2:] == ['say_hello', 'stop']
