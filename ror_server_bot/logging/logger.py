import logging
import logging.config
import logging.handlers
import os
from pathlib import Path
from typing import Any, Literal, override

from pathvalidate import sanitize_filepath

logger = logging.getLogger(__name__)

LOG_FILE_NAME = 'ror_server_bot.log'

LINE_FMT = '{asctime} | {levelname} | {filename}:{lineno} | {message}'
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
            'omit_repeated_times': False,
            'keywords': KEYWORDS,
        }
    return {
        'class': 'logging.StreamHandler',
        'level': level,
        'formatter': 'line',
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
    """
    handlers = {
        'console': _get_console_handler(console_style, console_log_level),
    }
    levels = [console_log_level]

    if log_dir is not None:
        log_dir = sanitize_filepath(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)

        handlers['file'] = {
            '()': LogFileHandler,
            'level': file_log_level,
            'formatter': 'line',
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
        'formatters': {
            'message': {'format': '{message}', 'style': '{'},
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
