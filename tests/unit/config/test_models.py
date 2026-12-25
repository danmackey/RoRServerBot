import pytest
from pydantic import ValidationError

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig


def make_config(**fields: str) -> RoRClientConfig:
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
