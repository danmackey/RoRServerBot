from pathlib import Path

import yaml

from .environment import BotSecrets, ClientSecrets
from .models import Config


def parse_yaml(file_path: Path) -> Config:
    """Parse a yaml file into a Config object.

    :param file_path: The path to the yaml file.
    :return: The Config object.
    :raises ValueError: If the file isn't valid.
    """
    try:
        data = yaml.safe_load(file_path.read_text('utf-8'))
    except yaml.MarkedYAMLError as e:
        # The original error quotes the line, which can hold a secret.
        position = ''
        if e.problem_mark is not None:
            position = (
                f' at line {e.problem_mark.line + 1}, '
                f'column {e.problem_mark.column + 1}'
            )
        raise ValueError(
            f'{file_path} is not valid YAML{position}. '
            'Check the quotes and the indentation'
        ) from None
    return Config.model_validate(data)


def parse_json(file_path: Path) -> Config:
    """Parse a json file into a Config object.

    :param file_path: The path to the json file.
    :return: The Config object.
    """
    return Config.model_validate_json(file_path.read_text('utf-8'))


def _apply_secrets(config: Config, env_file: Path) -> None:
    """Replace the secrets in a config with those from the environment and a
    `.env` file, where they are set.

    :param config: The config to change.
    :param env_file: The `.env` file, which doesn't have to exist.
    """
    bot = BotSecrets.load(env_file)
    if bot.discord_client_token is not None:
        config.discord_client_token = bot.discord_client_token

    for client_config in config.ror_clients:
        client = ClientSecrets.load(env_file, client_config.id)
        if client.password is not None:
            client_config.server.password = client.password
        if client.token is not None:
            client_config.user.token = client.token


def parse_file(file_path: Path) -> Config:
    """Parse a file into a Config object. Its relative paths start at the
    file's folder. Secrets come from environment variables, then from a
    `.env` file in that folder, then from the config file.

    :param file_path: The path to the config file.
    :return: The Config object.
    :raises ValueError: If the file's suffix isn't supported, or the file
    isn't valid.
    """
    match file_path.suffix:
        case '.json':
            config = parse_json(file_path)
        case '.yaml' | '.yml':
            config = parse_yaml(file_path)
        case suffix:
            raise ValueError(
                f'Unsupported config file type {suffix!r}. '
                'Use .yaml, .yml or .json'
            )

    folder = file_path.absolute().parent
    config.truck_blacklist = folder / config.truck_blacklist
    config.recordings_folder = folder / config.recordings_folder
    config.log_folder = folder / config.log_folder

    _apply_secrets(config, folder / '.env')

    return config
