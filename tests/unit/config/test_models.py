from pathlib import Path

import pytest
from pydantic import ValidationError

from ror_server_bot.config import (
    Announcements,
    Config,
    RoRClientConfig,
    ServerConfig,
    UserConfig,
)


def make_config(**fields: object) -> RoRClientConfig:
    """A valid config with the fields that every client needs"""
    return RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1'),
        user=UserConfig(),
        discord_channel_id=0,
        **fields,  # type: ignore[arg-type]
    )


def test_default_command_prefix() -> None:
    assert make_config().command_prefix == '-'


@pytest.mark.parametrize('prefix', ['-', '>', '/', 'bot:', '-!', 'é'])
def test_command_prefix_is_accepted(prefix: str) -> None:
    assert make_config(command_prefix=prefix).command_prefix == prefix


@pytest.mark.parametrize(('prefix', 'reason'), [
    ('', 'must not be empty'),
    (' ', 'must not contain spaces'),
    ('- ', 'must not contain spaces'),
    ('bot do', 'must not contain spaces'),
    ('-\n', 'must not contain spaces'),
    ('-\x00', 'must not contain spaces'),
    ('!', 'must not start with "!"'),
    ('!!', 'must not start with "!"'),
])
def test_command_prefix_is_refused(prefix: str, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        make_config(command_prefix=prefix)


def test_reconnection_tries() -> None:
    assert make_config().reconnection_tries == 10
    assert make_config(reconnection_tries=0).reconnection_tries == 0
    with pytest.raises(ValidationError, match='reconnection_tries'):
        make_config(reconnection_tries=-1)


def test_default_spawn() -> None:
    config = make_config()
    assert config.spawn_position == (0, 0, 0)
    assert config.spawn_rotation == 0


def test_spawn_is_accepted() -> None:
    config = make_config(spawn_position=[1.5, -2, 3e38], spawn_rotation=-90)
    assert config.spawn_position == (1.5, -2, 3e38)
    assert config.spawn_rotation == -90


@pytest.mark.parametrize(('value', 'reason'), [
    (float('nan'), 'finite number'),
    (float('inf'), 'finite number'),
    (float('-inf'), 'finite number'),
    (1e300, 'Too large'),
    (-1e300, 'Too large'),
    ('north', 'valid number'),
])
def test_spawn_is_refused(value: object, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        make_config(spawn_rotation=value)
    for index in range(3):
        position: list[object] = [0, 0, 0]
        position[index] = value
        with pytest.raises(ValidationError, match=reason):
            make_config(spawn_position=position)


@pytest.mark.parametrize('position', [[], [1, 2], [1, 2, 3, 4]])
def test_spawn_position_needs_three_numbers(position: list[int]) -> None:
    with pytest.raises(ValidationError, match='spawn_position'):
        make_config(spawn_position=position)


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost'])
def test_host_is_accepted(host: str) -> None:
    assert ServerConfig(host=host).host == host


@pytest.mark.parametrize('host', ['example.com', '::1', '256.0.0.1'])
def test_host_is_refused(host: str) -> None:
    with pytest.raises(ValidationError, match='to be an IPv4 address'):
        ServerConfig(host=host)


def test_password_without_a_value_is_empty() -> None:
    assert ServerConfig.model_validate({'password': None}).password == ''


@pytest.mark.parametrize(('color', 'expected'), [
    ('red', '#FF0000'),
    ('#abc', '#AABBCC'),
])
def test_announcement_color_becomes_six_digits(
    color: str,
    expected: str
) -> None:
    assert Announcements(color=color).color == expected


def test_announcements_without_messages_are_disabled() -> None:
    assert not Announcements(enabled=True).enabled
    assert Announcements(enabled=True, messages=['Hello']).enabled


def test_config_creates_folders(tmp_path: Path) -> None:
    truck_blacklist = tmp_path / 'trucks.json'
    truck_blacklist.write_text('[]')
    Config(
        truck_blacklist=truck_blacklist,
        recordings_folder=tmp_path / 'data' / 'recordings',
        log_folder=tmp_path / 'data' / 'logs',
        ror_clients=[make_config()],
    )
    assert (tmp_path / 'data' / 'recordings').is_dir()
    assert (tmp_path / 'data' / 'logs').is_dir()


@pytest.mark.parametrize(('filename', 'reason'), [
    ('missing.json', 'File not found'),
    ('folder.json', 'must be a file'),
    ('trucks.txt', 'must be a json file'),
])
def test_truck_blacklist_is_refused(
    tmp_path: Path,
    filename: str,
    reason: str
) -> None:
    (tmp_path / 'folder.json').mkdir()
    (tmp_path / 'trucks.txt').write_text('[]')
    with pytest.raises(ValidationError, match=reason):
        Config(
            truck_blacklist=tmp_path / filename,
            recordings_folder=tmp_path,
            log_folder=tmp_path,
            ror_clients=[make_config()],
        )


@pytest.mark.parametrize('field', [
    'log_file_max_bytes',
    'log_file_backup_count',
])
def test_log_rotation_cannot_be_turned_off(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        Config.model_validate({'ror_clients': [make_config()], field: 0})
