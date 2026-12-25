import logging
from pathlib import Path

from ror_server_bot.logging.logger import get_file_handler


def test_plain_log_file_is_utf8(tmp_path: Path) -> None:
    # Escaped, because isort skips files with non-ASCII text on Windows.
    name = '\u0418\u0432\u0430\u043d \U0001f69a'
    record = logging.LogRecord(
        name='test',
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s joined',
        args=(name,),
        exc_info=None,
    )

    handler = get_file_handler(tmp_path, 'log')
    try:
        handler.handle(record)
    finally:
        handler.close()

    (log_file,) = tmp_path.iterdir()
    assert f'{name} joined' in log_file.read_text(encoding='utf-8')
    # The default is already UTF-8 on Linux, so check that it isn't used.
    assert handler.encoding == 'utf-8'
