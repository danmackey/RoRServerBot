import re
from pathlib import Path
from typing import Self

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def get_client_env_prefix(client_id: str) -> str:
    """Get the start of the names of a client's environment variables.

    :param client_id: The id of the client in the config.
    :return: The prefix, such as `ROR_BOT_CLIENT_MY_SERVER_` for `my-server`.
    """
    name = re.sub('[^A-Z0-9]+', '_', client_id.upper())
    return f'ROR_BOT_CLIENT_{name}_'


class _Secrets(BaseSettings):
    """Secrets from the environment or a `.env` file. The environment takes
    priority, and an empty variable counts as not set."""

    model_config = SettingsConfigDict(
        env_file_encoding='utf-8',
        env_ignore_empty=True,
        extra='ignore',
        hide_input_in_errors=True,
    )


class BotSecrets(_Secrets):
    """The secrets that don't belong to one client."""

    model_config = SettingsConfigDict(env_prefix='ROR_BOT_')

    discord_client_token: SecretStr | None = None

    @classmethod
    def load(cls, env_file: Path) -> Self:
        """Read the secrets.

        :param env_file: The `.env` file, which doesn't have to exist.
        :return: The secrets, with None for each one that isn't set.
        """
        return cls(_env_file=env_file)


class ClientSecrets(_Secrets):
    """The secrets of one client. The names depend on its id."""

    password: SecretStr | None = None
    token: SecretStr | None = None

    @classmethod
    def load(cls, env_file: Path, client_id: str) -> Self:
        """Read the secrets of a client.

        :param env_file: The `.env` file, which doesn't have to exist.
        :param client_id: The id of the client in the config.
        :return: The secrets, with None for each one that isn't set.
        """
        return cls(
            _env_file=env_file,
            _env_prefix=get_client_env_prefix(client_id)
        )
