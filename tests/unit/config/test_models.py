import pytest
from pydantic import ValidationError

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig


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
