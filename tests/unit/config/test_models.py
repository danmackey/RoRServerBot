from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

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


def test_reconnection_interval() -> None:
    assert make_config().reconnection_interval == 5
    assert make_config(reconnection_interval=0).reconnection_interval == 0
    with pytest.raises(ValidationError, match='reconnection_interval'):
        make_config(reconnection_interval=-1)


def test_announcement_delay_is_accepted() -> None:
    assert Announcements(delay=1).delay == 1


@pytest.mark.parametrize('delay', [0, -1])
def test_announcement_delay_is_refused(delay: int) -> None:
    with pytest.raises(ValidationError, match='delay'):
        Announcements(delay=delay)


@pytest.mark.parametrize('model', [
    Announcements,
    Config,
    RoRClientConfig,
    ServerConfig,
    UserConfig,
])
def test_unknown_key_is_refused(model: type[BaseModel]) -> None:
    with pytest.raises(
        ValidationError,
        match='unknown_key\n  Extra inputs are not permitted'
    ):
        model.model_validate({'unknown_key': 1})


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


@pytest.mark.parametrize('host', [
    '127.0.0.1',
    'localhost',
    'example.com',
    'example.com.',
    'my_server-1.lan',
    'm\u00fcnchen.example',
])
def test_host_is_accepted(host: str) -> None:
    assert ServerConfig(host=host).host == host


@pytest.mark.parametrize(('host', 'reason'), [
    ('', 'Expected a hostname'),
    ('example.com:12000', 'Expected a hostname'),
    ('http://example.com', 'Expected a hostname'),
    ('example .com', 'Expected a hostname'),
    ('example.com\n', 'Expected a hostname'),
    ('::1', 'Expected a hostname'),
    ('example..com', 'Not a valid hostname'),
    ('a' * 64 + '.com', 'Not a valid hostname'),
])
def test_host_is_refused(host: str, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        ServerConfig(host=host)


def test_host_is_required() -> None:
    with pytest.raises(ValidationError, match='host\n  Field required'):
        ServerConfig.model_validate({'port': 12000})


def test_validation_error_hides_other_values() -> None:
    config = {
        'truck_blacklist': 'SECRET.txt',
        'ror_clients': [{
            'id': 'test',
            'enabled': True,
            'server': {'host': 'user:SECRET@example.com', 'port': 'SECRET'},
            'user': {},
            'announcements': {'color': 'SECRET'},
        }],
    }
    with pytest.raises(ValidationError) as exc_info:
        Config.model_validate(config)

    message = str(exc_info.value)
    for field in ('truck_blacklist', 'host', 'port', 'color'):
        assert field in message
    assert 'SECRET' not in message


@pytest.mark.parametrize('port', [1, 11999, 13000, 65535])
def test_port_is_accepted(port: int) -> None:
    assert ServerConfig(host='127.0.0.1', port=port).port == port


@pytest.mark.parametrize('port', [-1, 0, 65536])
def test_port_is_refused(port: int) -> None:
    with pytest.raises(ValidationError, match='port'):
        ServerConfig(host='127.0.0.1', port=port)


@pytest.mark.parametrize('name', [
    'a' * 39,
    '\u00e9' * 19 + 'a',
    '\U0001f697' * 9 + 'abc',
])
def test_name_is_accepted(name: str) -> None:
    assert len(name.encode()) == 39
    assert UserConfig(name=name).name == name


@pytest.mark.parametrize('name', [
    'a' * 40,
    '\u00e9' * 20,
    '\U0001f697' * 10,
])
def test_name_is_refused(name: str) -> None:
    assert len(name.encode()) == 40
    with pytest.raises(ValidationError, match='at most 39 bytes') as exc_info:
        UserConfig(name=name)
    assert name not in str(exc_info.value)


@pytest.mark.parametrize('language', ['en_US', 'de-DE', 'de', 'a' * 9])
def test_language_is_accepted(language: str) -> None:
    assert UserConfig(language=language).language == language


@pytest.mark.parametrize('language', [
    '',
    'a' * 10,
    'en US',
    'en_US\n',
    'fran\u00e7ais',
])
def test_language_is_refused(language: str) -> None:
    with pytest.raises(ValidationError, match='Expected a language code'):
        UserConfig(language=language)


def test_discord_channel_id_is_optional() -> None:
    config = RoRClientConfig(
        id='test',
        enabled=True,
        server=ServerConfig(host='127.0.0.1'),
        user=UserConfig(),
    )
    assert config.discord_channel_id is None


def test_secrets_without_a_value_are_empty() -> None:
    server = ServerConfig.model_validate({
        'host': '127.0.0.1',
        'password': None,
    })
    user = UserConfig.model_validate({'token': None})
    assert server.password.get_secret_value() == ''
    assert user.token.get_secret_value() == ''


def test_printed_config_shows_no_secret() -> None:
    config = Config.model_validate({
        'discord_client_token': 'SECRET-1',
        'ror_clients': [{
            'id': 'test',
            'enabled': True,
            'server': {'host': 'example.com', 'password': 'SECRET-2'},
            'user': {'token': 'SECRET-3'},
        }],
    })
    client = config.ror_clients[0]
    assert config.discord_client_token.get_secret_value() == 'SECRET-1'
    assert client.server.password.get_secret_value() == 'SECRET-2'
    assert client.user.token.get_secret_value() == 'SECRET-3'

    for text in (
        repr(config),
        str(config),
        str(config.model_dump()),
        config.model_dump_json(),
    ):
        assert 'example.com' in text
        assert 'SECRET' not in text


@pytest.mark.parametrize('ids', [
    ('test', 'test'),
    ('my-server', 'my_server'),
    ('my-server', 'My  Server'),
])
def test_client_ids_that_share_variables_are_refused(
    ids: tuple[str, str]
) -> None:
    clients = [make_config().model_copy(update={'id': id}) for id in ids]
    with pytest.raises(ValidationError, match='too similar'):
        Config(ror_clients=clients)


def test_different_client_ids_are_accepted() -> None:
    clients = [
        make_config().model_copy(update={'id': id})
        for id in ('server-1', 'server-12', 'server-1-b')
    ]
    assert len(Config(ror_clients=clients).ror_clients) == 3


@pytest.mark.parametrize(('color', 'expected'), [
    ('#ff0000', '#FF0000'),
    ('#abc', '#AABBCC'),
])
def test_announcement_color_becomes_six_digits(
    color: str,
    expected: str
) -> None:
    assert Announcements(color=color).color == expected


@pytest.mark.parametrize('color', [
    'yellow',
    'FFFF00',
    '#FFFF',
    '#FFFF0',
    '#FFFF00FF',
    '#GGGGGG',
    '#FFFF00\n',
])
def test_announcement_color_is_refused(color: str) -> None:
    with pytest.raises(ValidationError, match='Expected a hex color'):
        Announcements(color=color)


def test_announcements_without_messages_are_disabled() -> None:
    assert not Announcements(enabled=True).enabled
    assert Announcements(enabled=True, messages=['Hello']).enabled


def test_validation_does_not_touch_the_disk(tmp_path: Path) -> None:
    config = Config(
        truck_blacklist=tmp_path / 'missing.json',
        recordings_folder=tmp_path / 'data' / 'recordings',
        log_folder=tmp_path / 'data' / 'logs',
        ror_clients=[make_config()],
    )
    assert config.truck_blacklist == tmp_path / 'missing.json'
    assert list(tmp_path.iterdir()) == []


def test_truck_blacklist_must_be_a_json_file() -> None:
    with pytest.raises(ValidationError, match='must be a json file'):
        Config(
            truck_blacklist=Path('trucks.txt'),
            ror_clients=[make_config()],
        )


@pytest.mark.parametrize('field', [
    'log_file_max_bytes',
    'log_file_backup_count',
])
def test_log_rotation_cannot_be_turned_off(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        Config.model_validate({'ror_clients': [make_config()], field: 0})


def _make_client(client_id: str, *, enabled: bool = True) -> dict[str, object]:
    return {
        'id': client_id,
        'enabled': enabled,
        'server': {'host': 'example.com'},
        'user': {},
        'discord_channel_id': 200,
    }


def test_shared_discord_channel_is_refused() -> None:
    clients = [_make_client('first'), _make_client('second')]
    with pytest.raises(
        ValidationError,
        match="'first' and 'second' have the same discord_channel_id"
    ):
        Config.model_validate({'ror_clients': clients})


def test_disabled_client_can_share_a_discord_channel() -> None:
    clients = [_make_client('first', enabled=False), _make_client('second')]
    config = Config.model_validate({'ror_clients': clients})
    assert len(config.ror_clients) == 2
