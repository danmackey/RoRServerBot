import re
import struct
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    SecretStr,
)

from ror_server_bot.log import ConsoleStyle, LogLevel

from .environment import get_client_env_prefix


def check_float32(value: float) -> float:
    """Check that a number can be sent to the server.

    :param value: The number to check.
    :return: The same number.
    :raises ValueError: If the number doesn't fit a 32-bit float.
    """
    try:
        struct.pack('<f', value)
    except OverflowError as e:
        raise ValueError(f'Too large for a 32-bit float: {value}') from e
    return value


Float32 = Annotated[
    float,
    Field(allow_inf_nan=False),
    AfterValidator(check_float32)
]
"""A finite number that fits a 32-bit float, as RoRnet sends them."""


Secret = Annotated[
    SecretStr,
    # A key without a value is None in YAML.
    BeforeValidator(lambda v: '' if v is None else v)
]
"""Text that a printed config doesn't show."""


class ConfigModel(BaseModel):
    """The base of every config model."""

    # A validation error would otherwise show a rejected secret. Pydantic
    # uses the setting of the outermost model, so every model needs it.
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)

    @model_validator(mode='before')
    @classmethod
    def _check_keys(cls, data: Any) -> Any:
        # Pydantic's error for an unknown key shows the key. In YAML, a
        # missing space can make a secret part of one: {password:SECRET}.
        if isinstance(data, dict) and not all(
            isinstance(key, str) and re.fullmatch(r'\w+', key)
            for key in data
        ):
            raise ValueError(
                'Every key has to be text with only letters, digits and "_". '
                'Check that a space follows each colon'
            )
        return data


class ServerConfig(ConfigModel):
    host: str
    """The hostname or IPv4 address of the server."""

    port: int = Field(12000, ge=1, le=65535)

    password: Secret = SecretStr('')

    @field_validator('host', mode='after')
    @classmethod
    def _check_host(cls, v: str) -> str:
        if not re.fullmatch(r'[\w.-]+', v):
            raise ValueError(
                'Expected a hostname or an IPv4 address, without a port or '
                '"http://"'
            )

        try:
            # Resolving the name does this too, and the error that it raises
            # isn't an OSError like those of other failed connections.
            v.encode('idna')
        except UnicodeError:
            raise ValueError('Not a valid hostname') from None

        return v


class UserConfig(ConfigModel):
    name: str = 'RoR Server Bot'
    """The name that the bot has in the game, with at most 39 bytes in UTF-8.
    """

    token: Secret = SecretStr('')

    language: str = 'en_US'
    """The language that the bot tells the server, as a code such as `en_US`.
    """

    @field_validator('name', mode='after')
    @classmethod
    def _check_name(cls, v: str) -> str:
        # The field has 40 bytes in RoRnet. The server replaces the last one
        # with a null character.
        if len(v.encode()) > 39:
            raise ValueError(
                'The name must have at most 39 bytes in UTF-8, where a '
                'character other than an ASCII one takes at least 2'
            )
        return v

    @field_validator('language', mode='after')
    @classmethod
    def _check_language(cls, v: str) -> str:
        # The field has 10 bytes in RoRnet. The server reads it up to a null
        # character, so one byte has to stay free.
        if not re.fullmatch(r'[\w-]{1,9}', v, re.ASCII):
            raise ValueError(
                'Expected a language code such as en_US, with at most 9 '
                'characters'
            )
        return v


class Announcements(ConfigModel):
    # With 0, every frame step would send a message.
    delay: int = Field(300, gt=0)
    """Delay between announcements in seconds."""

    enabled: bool = False

    messages: list[str] = Field(default_factory=list)

    color: str = '#FFFF00'
    """The color to use for the announcements, as `#RGB` or `#RRGGBB`. The
    model stores it as `#RRGGBB`."""

    @field_validator('color', mode='after')
    @classmethod
    def _check_color(cls, v: str) -> str:
        if not re.fullmatch('#([0-9a-fA-F]{3}){1,2}', v):
            raise ValueError(
                "Expected a hex color such as '#FFFF00', not a color name"
            )
        digits = v[1:].upper()
        if len(digits) == 3:
            digits = ''.join(digit * 2 for digit in digits)
        return f'#{digits}'

    @model_validator(mode='after')
    def _set_disabled(self) -> Self:
        if not self.messages:
            self.enabled = False
        return self


class RoRClientConfig(ConfigModel):
    id: str

    enabled: bool
    """Whether to start the client."""

    server: ServerConfig
    """The server to connect to."""

    user: UserConfig
    """The user to connect as."""

    discord_channel_id: int | None = None
    """The id of the Discord channel that is linked to the server."""

    command_prefix: str = '-'
    """The text that a chat line has to start with to be a command. It can't
    be empty, contain spaces or start with `!`."""

    announcements: Announcements = Announcements()
    """The announcements to make on the server."""

    spawn_position: tuple[Float32, Float32, Float32] = (0.0, 0.0, 0.0)
    """The x, y and z that the bot starts at, in meters."""

    spawn_rotation: Float32 = 0.0
    """The rotation that the bot starts with, in degrees."""

    reconnection_interval: int = Field(5, ge=0)
    """The wait before the first new attempt, in seconds. It doubles after
    each further failure."""
    reconnection_tries: int = Field(10, ge=0)
    """The number of failures in a row after which the bot gives up. With 0,
    it never does."""

    @field_validator('command_prefix', mode='after')
    @classmethod
    def _check_command_prefix(cls, v: str) -> str:
        if not v:
            raise ValueError('The prefix must not be empty')
        if ' ' in v or not v.isprintable():
            raise ValueError(
                f'The prefix must not contain spaces or control characters: '
                f'{v!r}'
            )
        # The server keeps these lines for itself. See docs/protocol.md.
        if v.startswith('!'):
            raise ValueError(
                f'The prefix must not start with "!", because the server '
                f'treats such lines as server commands: {v!r}'
            )
        return v


class Config(ConfigModel):
    """Represents a configuration used to build RoR server bots

    `parse_file` makes the paths absolute, starting at the config file's
    folder. Validation doesn't touch the disk.
    """

    truck_blacklist: Path = Path('truck_blacklist.json')
    """Path to a json file containing a list of truck names to blacklist."""

    recordings_folder: Path = Path('recordings')
    """Path to the folder where recordings are stored."""

    log_folder: Path = Path('logs')
    """Path to the folder where logs are stored."""

    console_log_level: LogLevel = 'INFO'
    """The log level to use when logging to the console.

    Options:
    - DEBUG
    - INFO
    - WARNING
    - ERROR
    - CRITICAL"""

    console_style: ConsoleStyle = 'rich'
    """The style to use when logging to the console.

    rich: Use rich formatting
    basic: Use basic formatting"""

    file_log_level: LogLevel = 'INFO'
    """The log level to use when logging to a file, with the same options as
    `console_log_level`."""

    # The handler never rotates if either of these is 0.
    log_file_max_bytes: int = Field(10_000_000, ge=1)
    """The size in bytes at which a new log file starts."""

    log_file_backup_count: int = Field(5, ge=1)
    """The number of old log files to keep."""

    discord_client_token: Secret = SecretStr('')
    """The token of the Discord bot. Without one, the bot runs without
    Discord."""

    discord_guild_id: int | None = None
    """The id of the Discord server, which has the channels of all clients.
    `parse_file` requires it if there is a token."""

    ror_clients: list[RoRClientConfig] = Field(min_length=1)

    @field_validator('truck_blacklist', mode='after')
    @classmethod
    def _check_truck_blacklist(cls, v: Path) -> Path:
        if not v.suffix == '.json':
            raise ValueError('File must be a json file')
        return v

    @field_validator('ror_clients', mode='after')
    @classmethod
    def _check_client_ids(
        cls,
        v: list[RoRClientConfig]
    ) -> list[RoRClientConfig]:
        # Clients that share variables would send one server's password to
        # the other server.
        ids: dict[str, str] = {}
        for client in v:
            prefix = get_client_env_prefix(client.id)
            if prefix in ids:
                raise ValueError(
                    f'The client ids {ids[prefix]!r} and {client.id!r} are '
                    f'too similar: the environment variables of both start '
                    f'with {prefix}'
                )
            ids[prefix] = client.id
        return v

    @field_validator('ror_clients', mode='after')
    @classmethod
    def _check_discord_channels(
        cls,
        v: list[RoRClientConfig]
    ) -> list[RoRClientConfig]:
        # Discord commands find the game server by the channel.
        ids: dict[int, str] = {}
        for client in v:
            channel_id = client.discord_channel_id
            if not client.enabled or channel_id is None:
                continue
            if channel_id in ids:
                raise ValueError(
                    f'The clients {ids[channel_id]!r} and {client.id!r} have '
                    'the same discord_channel_id'
                )
            ids[channel_id] = client.id
        return v

    @field_validator('ror_clients', mode='after')
    @classmethod
    def _check_any_enabled(
        cls,
        v: list[RoRClientConfig]
    ) -> list[RoRClientConfig]:
        if not any(client.enabled for client in v):
            raise ValueError(
                'Every client is disabled. Set "enabled: true" for at least '
                'one'
            )
        return v
