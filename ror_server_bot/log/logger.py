import contextlib
import logging
import logging.config
import logging.handlers
import os
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal, override

logger = logging.getLogger(__name__)

LOG_FILE_NAME = 'ror_server_bot.log'

LINE_FMT = (
    '{asctime} | {levelname} | {client} | {filename}:{lineno} | {message}'
)
MESSAGE_FMT = '{client} | {message}'
"""The format for the rich console, which adds the rest in its own columns."""
MSEC_FMT = '%s.%03d'

KEYWORDS = [
    '[CHAT]',
    '[CMD]',
    '[EMIT]',
    '[EVENT]',
    '[GCMD]',
    '[HEAD]',
    '[NETQ]',
    '[PCKT]',
    '[PRIV]',
    '[RECV]',
    '[REC]',
    '[SEND]',
    '[STREAM]',
    '[USER]',
]
"""The tags that the rich console highlights."""

LogLevel = Literal['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
ConsoleStyle = Literal['rich', 'basic']

NO_CLIENT = '-'
"""What a line shows if it belongs to no client."""

# asyncio copies the context to each task, timer and callback, so everything
# that a client starts keeps its id.
_client: ContextVar[str] = ContextVar('client', default=NO_CLIENT)


@contextlib.contextmanager
def log_client(client_id: str) -> Iterator[None]:
    """Show the id of a client on the log lines of this block, and of the
    tasks and timers that it starts.

    :param client_id: The id of the client in the config.
    """
    # Escaped, because a console that can't encode the id would lose every
    # line of the client.
    token = _client.set(ascii(client_id)[1:-1])
    try:
        yield
    finally:
        _client.reset(token)


class ClientFilter(logging.Filter):
    """Adds the client that a line belongs to, as `client`, or
    `NO_CLIENT`.

    It has to be on the handlers, because a logger doesn't filter the lines
    of the loggers below it.
    """

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        record.client = _client.get()
        return True


class LogFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating file handler that keeps writing if it can't rotate

    Windows doesn't rename a file that another program has open. The base
    class then drops the line, after it has already removed an old file.
    """

    _has_warned = False

    @override
    def doRollover(self) -> None:
        """Start a new file, or stay with this one until the next line"""
        if self.stream:
            self.stream.close()
            # The base class opens the file again when it writes the line.
            self.stream = None  # type: ignore[assignment]
        try:
            # This fails if a file is in use, before anything has moved.
            os.rename(self.baseFilename, self.baseFilename)
            for number in range(1, self.backupCount + 1):
                old_file = f'{self.baseFilename}.{number}'
                if os.path.exists(old_file):
                    os.rename(old_file, old_file)

            super().doRollover()

            # The base class leaves these if the count was higher before.
            number = self.backupCount + 1
            while os.path.exists(f'{self.baseFilename}.{number}'):
                os.remove(f'{self.baseFilename}.{number}')
                number += 1
        except OSError as exc:
            if not self._has_warned:
                # Set it first, because this warning comes back to here.
                self._has_warned = True
                # The clients share the file, so it isn't about the one whose
                # line comes next.
                with log_client(NO_CLIENT):
                    logger.warning('Could not rotate the log file: %r', exc)
        else:
            self._has_warned = False


def _get_console_handler(
    style: ConsoleStyle,
    level: LogLevel
) -> dict[str, Any]:
    """Get the `dictConfig` entry of the console handler.

    :param style: The style of the console output
    :param level: The lowest level to show
    :return: The entry for the handler
    """
    if style == 'rich':
        return {
            'class': 'rich.logging.RichHandler',
            'level': level,
            'formatter': 'message',
            'filters': ['client'],
            'omit_repeated_times': False,
            'keywords': KEYWORDS,
        }
    return {
        'class': 'logging.StreamHandler',
        'level': level,
        'formatter': 'line',
        'filters': ['client'],
        'stream': 'ext://sys.stdout',
    }


def configure_logging(
    *,
    console_log_level: LogLevel,
    console_style: ConsoleStyle,
    file_log_level: LogLevel,
    log_file_max_bytes: int,
    log_file_backup_count: int,
    log_dir: Path | None = None,
) -> None:
    """Configure the logging module.

    The levels apply to the bot's own loggers. Those of other packages log
    from `WARNING` up.

    :param console_log_level: The lowest level to show in the console
    :param console_style: The style of the console output
    :param file_log_level: The lowest level to write to the log file
    :param log_file_max_bytes: The size at which a new log file starts
    :param log_file_backup_count: The number of old log files to keep
    :param log_dir: The directory in which to store the log files. If
    None, no log file will be written
    :raises OSError: If the directory can't be created
    :raises ValueError: If the log file can't be opened, with the reason as
    its cause, or if the path isn't valid
    """
    handlers = {
        'console': _get_console_handler(console_style, console_log_level),
    }
    levels = [console_log_level]

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        # The file handler drops `..` without following symlinks, so it could
        # end up in another folder than the one that was created.
        log_dir = log_dir.resolve()

        handlers['file'] = {
            '()': LogFileHandler,
            'level': file_log_level,
            'formatter': 'line',
            'filters': ['client'],
            # The name stays the same for every start, because the backup
            # count only covers files with the same name.
            'filename': log_dir / LOG_FILE_NAME,
            'maxBytes': log_file_max_bytes,
            'backupCount': log_file_backup_count,
            'encoding': 'utf-8',
        }
        levels.append(file_log_level)

    level_numbers = logging.getLevelNamesMapping()

    logging.config.dictConfig({
        'version': 1,
        # The modules create their loggers before this runs.
        'disable_existing_loggers': False,
        'filters': {'client': {'()': ClientFilter}},
        'formatters': {
            'message': {'format': MESSAGE_FMT, 'style': '{'},
            'line': {
                '()': 'logging.Formatter',
                'fmt': LINE_FMT,
                'style': '{',
                '.': {'default_msec_format': MSEC_FMT},
            },
        },
        'handlers': handlers,
        'root': {'level': 'WARNING', 'handlers': list(handlers)},
        'loggers': {
            # No lower than a handler needs, so that isEnabledFor() is False
            # for a line that nothing writes.
            'ror_server_bot': {
                'level': min(level_numbers[level] for level in levels),
            },
        },
    })
