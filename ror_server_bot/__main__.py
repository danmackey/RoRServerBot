import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Iterable
from pathlib import Path

from pydantic import ValidationError

from ror_server_bot.log import configure_logging

from .config import parse_file
from .event_loop import BotEventLoop
from .ror_bot import ClientSupervisor

# With `python -m`, `__name__` isn't in the package, whose logger is the one
# that `configure_logging` sets up.
logger = logging.getLogger(__package__)


def _parse_args() -> argparse.Namespace:
    """Parse the command line. Exits with code 2 if it isn't valid."""
    parser = argparse.ArgumentParser(
        prog='ror-server-bot',
        description='Connect to the Rigs of Rods servers in a config file.',
    )
    parser.add_argument(
        '--config',
        type=Path,
        default=Path('config.yaml'),
        metavar='PATH',
        help='the config file (default: %(default)s in the current directory)',
    )
    return parser.parse_args()


def _get_problems(error: Exception) -> list[str]:
    """Describe an error from loading the config, without secrets.

    :param error: The error that `parse_file` raised.
    :return: Each problem with the config, after the name of its field.
    """
    if not isinstance(error, ValidationError):
        return [str(error)]

    problems = []
    for problem in error.errors(include_input=False, include_url=False):
        field = '.'.join(str(part) for part in problem['loc'])
        message = problem['msg'].removeprefix('Value error, ')
        problems.append(f'{field}: {message}' if field else message)
    return problems


def _print_problems(config_path: Path, problems: Iterable[str]) -> None:
    """Tell the user why the bot can't start with a config.

    :param config_path: The path to the config file.
    :param problems: The problems with it.
    """
    print(
        f'Could not load {config_path}:',
        *problems,
        sep='\n  ',
        file=sys.stderr
    )


async def _run(supervisors: Iterable[ClientSupervisor]) -> None:
    """Run every client until it stops by itself, or a signal asks for it.

    :param supervisors: The supervisors of the clients.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    assert task is not None

    # asyncio.run handles only Control+C. The loop's own signal handlers
    # don't exist on Windows.
    stop_signals = [signal.SIGTERM]
    if sys.platform == 'win32':
        stop_signals.append(signal.SIGBREAK)
    for stop_signal in stop_signals:
        signal.signal(
            stop_signal,
            lambda *_: loop.call_soon_threadsafe(task.cancel)
        )

    async with asyncio.TaskGroup() as tg:
        for supervisor in supervisors:
            tg.create_task(supervisor.run())


def main() -> int:
    """Run the bot.

    :return: The exit code: 0 after a request to stop, 1 if every enabled
    client stopped by itself, and 2 if the config can't be loaded or
    its folders can't be used.
    """
    config_path: Path = _parse_args().config
    try:
        config = parse_file(config_path)
    except (OSError, ValueError) as e:
        _print_problems(config_path, _get_problems(e))
        return 2

    try:
        configure_logging(
            console_log_level=config.console_log_level,
            console_style=config.console_style,
            file_log_level=config.file_log_level,
            log_file_max_bytes=config.log_file_max_bytes,
            log_file_backup_count=config.log_file_backup_count,
            log_dir=config.log_folder,
        )
    except (OSError, ValueError) as e:
        # If the file can't be opened, only the cause says why.
        _print_problems(config_path, [f'log_folder: {e.__cause__ or e}'])
        return 2

    try:
        config.recordings_folder.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as e:
        _print_problems(config_path, [f'recordings_folder: {e}'])
        return 2

    supervisors = []
    for client_config in config.ror_clients:
        if client_config.enabled:
            supervisors.append(ClientSupervisor(
                client_config,
                config.recordings_folder
            ))
        else:
            logger.info('Skipping %r, which is disabled', client_config.id)

    try:
        asyncio.run(_run(supervisors), loop_factory=BotEventLoop)
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 0
    # Every supervisor gave up or was rejected.
    return 1


if __name__ == '__main__':
    sys.exit(main())
