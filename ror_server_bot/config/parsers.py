from pathlib import Path

import yaml

from .models import Config


def parse_yaml(file_path: Path) -> Config:
    """Parse a yaml file into a Config object.

    :param file_path: The path to the yaml file.
    :return: The Config object.
    """
    return Config.model_validate(yaml.safe_load(file_path.read_text('utf-8')))


def parse_json(file_path: Path) -> Config:
    """Parse a json file into a Config object.

    :param file_path: The path to the json file.
    :return: The Config object.
    """
    return Config.model_validate_json(file_path.read_text('utf-8'))


def parse_file(file_path: Path) -> Config:
    """Parse a file into a Config object.

    :param file_path: The path to the config file.
    :return: The Config object.
    :raises ValueError: If the file's suffix isn't supported.
    """
    match file_path.suffix:
        case '.json':
            return parse_json(file_path)
        case '.yaml' | '.yml':
            return parse_yaml(file_path)
        case suffix:
            raise ValueError(
                f'Unsupported config file type {suffix!r}. '
                'Use .yaml, .yml or .json'
            )
