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
