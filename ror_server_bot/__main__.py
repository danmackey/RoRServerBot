import asyncio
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

    supervisors = [ClientSupervisor(cfg) for cfg in config.ror_clients]

    async def main() -> None:
        async with asyncio.TaskGroup() as tg:
            for supervisor in supervisors:
                tg.create_task(supervisor.run())

    asyncio.run(main())
    # Every supervisor gave up or was rejected.
    sys.exit(1)
