import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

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


@pytest.fixture(autouse=True)
def _no_secrets_in_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the variables of the machine out of the tests"""
    for name in list(os.environ):
        if name.upper().startswith('ROR_BOT_'):
            monkeypatch.delenv(name)


def write_config(
    folder: Path,
    *,
    suffix: str = '.yaml',
    server: dict[str, Any] | None = None,
    user: dict[str, Any] | None = None,
    **fields: Any
) -> Path:
    """Write a config with a client named `my-server`"""
    path = folder / f'config{suffix}'
    # JSON is also valid YAML.
    path.write_text(json.dumps({
        'ror_clients': [{
            'id': 'my-server',
            'enabled': True,
            'server': {'host': '127.0.0.1'} | (server or {}),
            'user': user or {},
        }],
        **fields,
    }))
    return path


def test_sample_config_matches_schema() -> None:
    sample = _REPO_ROOT / 'config.example.yaml'
    config = parse_file(sample)

    # A missing key gets a default silently.
    sample_keys = _key_paths(yaml.safe_load(sample.read_text()))
    assert sample_keys == _key_paths(config.model_dump())
    # Validation doesn't look for the file.
    assert config.truck_blacklist.is_file()


def test_import_creates_nothing(tmp_path: Path) -> None:
    subprocess.run(
        [sys.executable, '-c', 'import ror_server_bot.config'],
        cwd=tmp_path,
        check=True,
    )
    assert list(tmp_path.iterdir()) == []


def test_relative_paths_start_at_the_config_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / 'bot'
    folder.mkdir()
    write_config(folder, log_folder='data/logs')
    monkeypatch.chdir(tmp_path)

    config = parse_file(Path('bot/config.yaml'))
    # A later change of directory makes no difference.
    monkeypatch.chdir(folder)

    assert config.truck_blacklist == folder / 'truck_blacklist.json'
    assert config.recordings_folder == folder / 'recordings'
    assert config.log_folder == folder / 'data' / 'logs'
    assert [path.name for path in folder.iterdir()] == ['config.yaml']


def test_absolute_path_stays(tmp_path: Path) -> None:
    logs = tmp_path / 'logs'
    folder = tmp_path / 'bot'
    folder.mkdir()
    config = parse_file(write_config(folder, log_folder=str(logs)))
    assert config.log_folder == logs


@pytest.mark.parametrize(
    ('in_environment', 'in_env_file', 'in_config', 'expected'),
    [
        ('environment', 'env-file', 'config', 'environment'),
        (None, 'env-file', 'config', 'env-file'),
        (None, None, 'config', 'config'),
        (None, None, None, ''),
        # An empty variable counts as not set.
        ('', 'env-file', 'config', 'env-file'),
        ('', '', 'config', 'config'),
    ]
)
def test_secret_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    in_environment: str | None,
    in_env_file: str | None,
    in_config: str | None,
    expected: str
) -> None:
    path = write_config(
        tmp_path,
        server={'password': in_config},
        user={'token': in_config},
        discord_client_token=in_config,
        discord_guild_id=1
    )
    names = (
        'ROR_BOT_CLIENT_MY_SERVER_PASSWORD',
        'ROR_BOT_CLIENT_MY_SERVER_TOKEN',
        'ROR_BOT_DISCORD_CLIENT_TOKEN',
    )
    if in_env_file is not None:
        (tmp_path / '.env').write_text(
            ''.join(f'{name}={in_env_file}\n' for name in names)
        )
    if in_environment is not None:
        for name in names:
            monkeypatch.setenv(name, in_environment)

    config = parse_file(path)

    client = config.ror_clients[0]
    for secret in (
        client.server.password,
        client.user.token,
        config.discord_client_token,
    ):
        assert secret.get_secret_value() == expected


def test_env_file_is_read_from_the_config_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / 'bot'
    folder.mkdir()
    path = write_config(folder)
    name = 'ROR_BOT_CLIENT_MY_SERVER_PASSWORD'
    (folder / '.env').write_text(f'{name}=right')
    (tmp_path / '.env').write_text(f'{name}=wrong')
    monkeypatch.chdir(tmp_path)

    password = parse_file(path).ror_clients[0].server.password
    assert password.get_secret_value() == 'right'


def test_each_client_gets_its_own_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    client = {
        'enabled': True,
        'server': {'host': '127.0.0.1'},
        'user': {},
    }
    path = write_config(tmp_path, ror_clients=[
        client | {'id': id} for id in ('one', 'one-more', 'other')
    ])
    monkeypatch.setenv('ROR_BOT_CLIENT_ONE_PASSWORD', 'first')
    monkeypatch.setenv('ROR_BOT_CLIENT_ONE_MORE_PASSWORD', 'second')

    assert [
        client.server.password.get_secret_value()
        for client in parse_file(path).ror_clients
    ] == ['first', 'second', '']


@pytest.mark.parametrize('secret', [
    '12345',
    'true',
    'null',
    '{"a": 1}',
    'with space',
    'a#b #c',
    '$HOME',
    'p\u00e4ss',
])
@pytest.mark.parametrize('source', ['environment', 'env file'])
def test_secret_is_taken_literally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    secret: str,
    source: str
) -> None:
    path = write_config(tmp_path)
    name = 'ROR_BOT_CLIENT_MY_SERVER_PASSWORD'
    if source == 'environment':
        monkeypatch.setenv(name, secret)
    else:
        (tmp_path / '.env').write_text(f"{name}='{secret}'", 'utf-8')

    password = parse_file(path).ror_clients[0].server.password
    assert password.get_secret_value() == secret


def test_escapes_in_env_file(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    (tmp_path / '.env').write_text(
        r"ROR_BOT_CLIENT_MY_SERVER_PASSWORD='it\'s \\ here'"
    )
    password = parse_file(path).ror_clients[0].server.password
    assert password.get_secret_value() == r"it's \ here"


@pytest.mark.parametrize('suffix', ['.yaml', '.json'])
@pytest.mark.parametrize(('fields', 'location'), [
    ({'server': {'password': 987654}}, 'ror_clients.0.server.password'),
    ({'user': {'token': 987654}}, 'ror_clients.0.user.token'),
    ({'discord_client_token': 987654}, 'discord_client_token'),
])
def test_validation_error_hides_secret(
    tmp_path: Path,
    suffix: str,
    fields: dict[str, Any],
    location: str
) -> None:
    path = write_config(tmp_path, suffix=suffix, **fields)
    with pytest.raises(ValidationError) as exc_info:
        parse_file(path)

    message = str(exc_info.value)
    assert location in message
    assert 'should be a valid string' in message
    assert '987654' not in message


@pytest.mark.parametrize('suffix', ['.yaml', '.json'])
@pytest.mark.parametrize(('fields', 'location'), [
    ({'log_file_type': 'gzip'}, 'log_file_type'),
    ({'server': {'hots': 'SECRET'}}, 'ror_clients.0.server.hots'),
    ({'user': {'tokens': 'SECRET'}}, 'ror_clients.0.user.tokens'),
])
def test_unknown_key_is_named_without_its_value(
    tmp_path: Path,
    suffix: str,
    fields: dict[str, Any],
    location: str
) -> None:
    path = write_config(tmp_path, suffix=suffix, **fields)
    with pytest.raises(ValidationError) as exc_info:
        parse_file(path)

    message = str(exc_info.value)
    assert f'{location}\n  Extra inputs are not permitted' in message
    assert 'SECRET' not in message


@pytest.mark.parametrize('text', [
    '{discord_client_token:SECRET}',
    '{discord_client_token SECRET}',
    '{discord_client_token=SECRET}',
    '{discord_client_token-SECRET}',
    'ror_clients: [{server: {host: a, password:SECRET}}]',
    'ror_clients: [{user: {token:SECRET}}]',
    # YAML reads this key as a number.
    '{log_folder: logs, 987654}',
])
def test_secret_in_a_key_is_hidden(tmp_path: Path, text: str) -> None:
    path = tmp_path / 'config.yaml'
    path.write_text(text)
    with pytest.raises(
        ValidationError,
        match='space follows each colon'
    ) as exc_info:
        parse_file(path)

    message = ''.join(traceback.format_exception(exc_info.value))
    assert 'SECRET' not in message
    assert '987654' not in message


@pytest.mark.parametrize('value', [
    'SECRET: 1',
    '"SECRET',
    '*SECRET',
    '!SECRET',
    '@SECRET',
])
def test_yaml_error_hides_secret(tmp_path: Path, value: str) -> None:
    path = tmp_path / 'config.yaml'
    path.write_text(f'log_folder: logs\ndiscord_client_token: {value}\n')
    with pytest.raises(ValueError, match='not valid YAML at line') as exc_info:
        parse_file(path)

    text = ''.join(traceback.format_exception(exc_info.value))
    assert 'config.yaml' in text
    assert 'SECRET' not in text


@pytest.mark.parametrize('tag', ['int', 'bool', 'timestamp'])
def test_yaml_value_error_hides_secret(tmp_path: Path, tag: str) -> None:
    path = tmp_path / 'config.yaml'
    path.write_text(f'discord_client_token: !!{tag} hunter\n')
    with pytest.raises(ValueError, match='not valid YAML') as exc_info:
        parse_file(path)

    text = ''.join(traceback.format_exception(exc_info.value))
    assert 'hunter' not in text


def test_env_file_with_wrong_encoding_is_named(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    (tmp_path / '.env').write_text('ROR_BOT_X=1', encoding='utf-16')
    with pytest.raises(ValueError, match=r'\.env is not a UTF-8'):
        parse_file(path)


def test_json_syntax_error_hides_secret(tmp_path: Path) -> None:
    path = tmp_path / 'config.json'
    path.write_text('{"discord_client_token": "SECRET}')
    with pytest.raises(ValidationError, match='Invalid JSON') as exc_info:
        parse_file(path)
    assert 'SECRET' not in str(exc_info.value)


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


@pytest.mark.parametrize('in_environment', [False, True])
def test_discord_token_needs_a_guild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    in_environment: bool
) -> None:
    fields: dict[str, Any] = {}
    if in_environment:
        monkeypatch.setenv('ROR_BOT_DISCORD_CLIENT_TOKEN', 'SECRET')
    else:
        fields = {'discord_client_token': 'SECRET'}

    with pytest.raises(ValueError, match='discord_guild_id: Set') as info:
        parse_file(write_config(tmp_path, **fields))
    assert 'SECRET' not in str(info.value)

    config = parse_file(write_config(tmp_path, discord_guild_id=1, **fields))
    assert config.discord_guild_id == 1


def test_discord_guild_without_a_token(tmp_path: Path) -> None:
    config = parse_file(write_config(tmp_path, discord_guild_id=1))
    assert not config.discord_client_token.get_secret_value()
