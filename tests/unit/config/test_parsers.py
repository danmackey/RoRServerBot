import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from ror_server_bot.config import parse_file

_REPO_ROOT = Path(__file__).parents[3]


def _key_paths(value: Any, prefix: str = '') -> set[str]:
    """Collect the dotted path of every key in nested dicts and lists"""
    if isinstance(value, dict):
        return {
            path
            for key, child in value.items()
            for path in (
                f'{prefix}{key}',
                *_key_paths(child, f'{prefix}{key}.'),
            )
        }
    if isinstance(value, list):
        return {path for child in value for path in _key_paths(child, prefix)}
    return set()


def test_sample_config_matches_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    # The sample's paths are relative to the repo root.
    monkeypatch.chdir(_REPO_ROOT)
    sample = Path('config.example.yaml')

    # Validation creates the folders that the config names.
    with patch.object(Path, 'mkdir'):
        config = parse_file(sample)

    # Unknown keys are dropped and missing ones get a default, both silently.
    sample_keys = _key_paths(yaml.safe_load(sample.read_text()))
    assert sample_keys == _key_paths(config.model_dump())


@pytest.mark.parametrize('suffix', ['.yaml', '.yml', '.json'])
def test_config_is_read_as_utf_8(tmp_path: Path, suffix: str) -> None:
    (tmp_path / 'blacklist.json').write_text('[]')
    config = {
        'truck_blacklist': str(tmp_path / 'blacklist.json'),
        'recordings_folder': str(tmp_path / 'recordings'),
        'log_folder': str(tmp_path / 'logs'),
        'ror_clients': [{
            'id': 'test',
            'enabled': True,
            'server': {'host': '127.0.0.1'},
            'user': {},
            'discord_channel_id': 0,
            'command_prefix': '§',
        }],
    }
    # Neither text is valid in the other format: YAML doesn't allow tabs here.
    if suffix == '.json':
        text = json.dumps(config, ensure_ascii=False, indent='\t')
    else:
        text = yaml.safe_dump(config, allow_unicode=True)
    file = tmp_path / f'config{suffix}'
    file.write_text(text, encoding='utf-8')

    assert parse_file(file).ror_clients[0].command_prefix == '§'


def test_unsupported_suffix_names_the_supported_ones() -> None:
    with pytest.raises(
        ValueError,
        match=r"'\.xml'.*\.yaml, \.yml or \.json"
    ):
        parse_file(Path('config.xml'))
