import logging
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.logging import RichHandler

import ror_server_bot
from ror_server_bot.log import configure_logging, log_client
from ror_server_bot.log.logger import KEYWORDS, LOG_FILE_NAME


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Undo what `configure_logging` does to the loggers of the process"""
    root = logging.getLogger()
    bot = logging.getLogger('ror_server_bot')
    handlers = root.handlers[:]
    levels = root.level, bot.level
    yield
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        if handler not in handlers:
            handler.close()
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(levels[0])
    bot.setLevel(levels[1])


def configure(log_dir: Path | None, **options: Any) -> None:
    """Configure logging with the defaults of the config"""
    configure_logging(**{
        'console_log_level': 'INFO',
        'console_style': 'basic',
        'file_log_level': 'INFO',
        'log_file_max_bytes': 10_000_000,
        'log_file_backup_count': 5,
        'log_dir': log_dir,
        **options,
    })


def read_log(log_dir: Path) -> str:
    return (log_dir / LOG_FILE_NAME).read_text(encoding='utf-8')


def test_log_file_is_utf8(tmp_path: Path) -> None:
    # Escaped, because isort skips files with non-ASCII text on Windows.
    name = '\u0418\u0432\u0430\u043d \U0001f69a'
    configure(tmp_path)
    logging.getLogger('ror_server_bot.test').info('%s joined', name)

    assert f'{name} joined' in read_log(tmp_path)
    # The default can be UTF-8 already, as on Linux, so check that the
    # encoding was given.
    (handler,) = (
        handler for handler in logging.getLogger().handlers
        if isinstance(handler, logging.FileHandler)
    )
    assert handler.encoding == 'utf-8'


def test_line_format(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str]
) -> None:
    configure(tmp_path)
    logger = logging.getLogger('ror_server_bot.test')
    record = logger.makeRecord(
        logger.name, logging.INFO, 'bot.py', 7, 'hello', (), None
    )
    record.msecs = 42.0
    logger.handle(record)

    line = read_log(tmp_path)
    assert re.fullmatch(
        r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.042 \| INFO \| - \| bot\.py:7 \| '
        r'hello\n',
        line
    )
    assert capsys.readouterr().out == line


@pytest.mark.parametrize('style', ['basic', 'rich'])
def test_client_id(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    style: str
) -> None:
    configure(tmp_path, console_style=style)
    logger = logging.getLogger('ror_server_bot.test')
    with log_client('first'):
        with log_client('second'):
            logger.info('inner')
        logger.info('outer')
    logger.info('none')

    clients = ['second', 'first', '-']
    console = capsys.readouterr().out
    assert re.findall(r'(\S+) \| \S+ \| \w+$', read_log(tmp_path), re.M) == (
        clients
    )
    if style == 'basic':
        assert console == read_log(tmp_path)
    else:
        assert re.findall(r'(\S+) \| (?:inner|outer|none)', console) == clients


def test_client_id_is_escaped(tmp_path: Path) -> None:
    configure(tmp_path)
    with log_client('\u0418\n1'):
        logging.getLogger('ror_server_bot.test').info('hello')

    assert r' | \u0418\n1 | ' in read_log(tmp_path)


def test_log_file_rotates(tmp_path: Path) -> None:
    max_bytes = 1000
    # The limit also covers the files of earlier starts.
    for start in range(2):
        configure(
            tmp_path,
            log_file_max_bytes=max_bytes,
            log_file_backup_count=2
        )
        for number in range(100):
            logging.getLogger('ror_server_bot.test').info(
                'start %d line %d',
                start,
                number
            )

    sizes = {file.name: file.stat().st_size for file in tmp_path.iterdir()}
    assert sizes.keys() == {
        LOG_FILE_NAME,
        f'{LOG_FILE_NAME}.1',
        f'{LOG_FILE_NAME}.2',
    }
    # On Windows, each line ends with one more byte than the handler counts.
    assert max(sizes.values()) <= max_bytes * 1.05
    assert 'start 1 line 99\n' in read_log(tmp_path)


@pytest.mark.parametrize('locked', ['', '.1', '.3'])
def test_failed_rotation_loses_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    locked: str
) -> None:
    old_files = [tmp_path / f'{LOG_FILE_NAME}.{n}' for n in (1, 2, 3)]
    for file in old_files:
        file.write_text(file.name)
    configure(tmp_path, log_file_max_bytes=200, log_file_backup_count=3)
    logger = logging.getLogger('ror_server_bot.test')
    rename = os.rename

    def refuse_locked(source: str, target: str) -> None:
        """Do what Windows does while another program has a file open"""
        if Path(source).name == f'{LOG_FILE_NAME}{locked}':
            raise PermissionError
        rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'rename', refuse_locked)
        with log_client('first'):
            for number in range(20):
                logger.info('line %d', number)
    text = read_log(tmp_path)
    assert re.findall(r'line (\d+)', text) == [
        str(number) for number in range(20)
    ]
    # The warning isn't about the client whose line came next.
    assert re.findall(r'(\S+) \| \S+ \| Could not rotate the', text) == ['-']
    assert [file.read_text() for file in old_files] == [
        file.name for file in old_files
    ]

    logger.info('after')
    assert read_log(tmp_path).endswith('after\n')
    assert 'line 19' in old_files[0].read_text()


def test_lower_backup_count_removes_old_files(tmp_path: Path) -> None:
    for number in range(1, 6):
        (tmp_path / f'{LOG_FILE_NAME}.{number}').write_text('old')
    configure(tmp_path, log_file_max_bytes=1, log_file_backup_count=2)
    for _ in range(2):
        logging.getLogger('ror_server_bot.test').info('hello')

    assert {file.name for file in tmp_path.iterdir()} == {
        LOG_FILE_NAME,
        f'{LOG_FILE_NAME}.1',
        f'{LOG_FILE_NAME}.2',
    }


@pytest.mark.parametrize(('console', 'file', 'expected'), [
    ('INFO', 'INFO', logging.INFO),
    ('DEBUG', 'INFO', logging.DEBUG),
    ('INFO', 'DEBUG', logging.DEBUG),
    ('ERROR', 'WARNING', logging.WARNING),
])
def test_levels(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    console: str,
    file: str,
    expected: int
) -> None:
    # The modules of the bot create theirs before the setup too.
    logger = logging.getLogger('ror_server_bot.test')
    configure(tmp_path, console_log_level=console, file_log_level=file)
    names = ['DEBUG', 'INFO', 'WARNING', 'ERROR']
    for name in names:
        logger.log(getattr(logging, name), 'at %s', name)

    assert logger.getEffectiveLevel() == expected
    for text, level in (
        (capsys.readouterr().out, console),
        (read_log(tmp_path), file),
    ):
        logged = re.findall(r'at (\w+)$', text, re.MULTILINE)
        assert logged == names[names.index(level):]


@pytest.mark.parametrize('name', ['asyncio', 'discord'])
def test_other_packages_log_from_warning(tmp_path: Path, name: str) -> None:
    configure(tmp_path, console_log_level='DEBUG', file_log_level='DEBUG')
    logger = logging.getLogger(name)
    logger.info('hidden')
    logger.warning('shown')

    assert logger.getEffectiveLevel() == logging.WARNING
    text = read_log(tmp_path)
    assert 'hidden' not in text
    assert 'shown' in text


@pytest.mark.skipif(
    sys.platform == 'win32',
    reason='Windows forbids the name'
)
def test_log_folder_is_not_changed(tmp_path: Path) -> None:
    folder = tmp_path / 'bot:1' / 'logs'
    configure(folder)

    assert (folder / LOG_FILE_NAME).is_file()
    assert [path.name for path in tmp_path.iterdir()] == ['bot:1']


@pytest.mark.skipif(
    sys.platform == 'win32',
    reason='Windows needs extra rights to create a symlink'
)
def test_log_folder_above_symlink(tmp_path: Path) -> None:
    release = tmp_path / 'releases' / '5'
    release.mkdir(parents=True)
    current = tmp_path / 'current'
    current.symlink_to(release)
    configure(current / '..' / 'logs')

    # The system follows the symlink before it applies the `..`.
    assert (tmp_path / 'releases' / 'logs' / LOG_FILE_NAME).is_file()
    assert not (tmp_path / 'logs').exists()


def test_console_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    configure(None, console_style='rich', file_log_level='DEBUG')

    (handler,) = logging.getLogger().handlers
    assert isinstance(handler, RichHandler)
    assert handler.keywords == KEYWORDS
    assert not any(tmp_path.iterdir())
    # The file level has no effect without a file.
    assert not logging.getLogger('ror_server_bot').isEnabledFor(logging.DEBUG)


def test_every_tag_is_highlighted() -> None:
    package = Path(ror_server_bot.__file__).parent
    tags = {
        tag
        for file in package.rglob('*.py')
        if file.name != 'logger.py'
        for prefix in re.findall(
            r"""['"]((?:\[[A-Z\d_]+\] ?)+)""",
            file.read_text(encoding='utf-8')
        )
        for tag in re.findall(r'\[\w+\]', prefix)
    }
    # The connection picks one of these for each message.
    tags |= {'[CHAT]', '[PRIV]'}
    assert tags == set(KEYWORDS)
