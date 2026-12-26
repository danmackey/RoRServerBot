import asyncio
import signal
import sys
from pathlib import Path

from ror_server_bot.logging import configure_logging

from .config import parse_file
from .ror_bot import ClientSupervisor

if __name__ == '__main__':
    config = parse_file(Path('config.yaml'))

    configure_logging(
        console_log_level=config.console_log_level,
        console_style=config.console_style,
        file_log_level=config.file_log_level,
        log_file_max_bytes=config.log_file_max_bytes,
        log_file_backup_count=config.log_file_backup_count,
        log_dir=config.log_folder,
    )
    config.recordings_folder.mkdir(parents=True, exist_ok=True)

    supervisors = [ClientSupervisor(cfg) for cfg in config.ror_clients]

    async def main() -> None:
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

    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        sys.exit(0)
    # Every supervisor gave up or was rejected.
    sys.exit(1)
