import faulthandler
from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from _pytest.faulthandler import fault_handler_stderr_fd_key

# `stream_recorder` creates its recordings folder when it is imported. Import
# it here first with `mkdir` disabled, so that collection writes nothing.
# Remove this when #61 moves the folder creation out of the import.
with patch.object(Path, 'mkdir'):
    import ror_server_bot.ror_bot.stream_recorder  # noqa: F401

_TESTS_DIR = Path(__file__).parent

_TIERS = {
    'unit': 'Unit tests for individual components',
    'integration': 'Integration tests for combined components',
}


def pytest_configure(config: pytest.Config) -> None:
    """Register a marker for each tier"""
    for tier, description in _TIERS.items():
        config.addinivalue_line('markers', f'{tier}: {description}')


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark each test with the tier whose folder it is in"""
    for item in items:
        try:
            tier = item.path.relative_to(_TESTS_DIR).parts[0]
        except ValueError:
            continue
        if tier in _TIERS:
            item.add_marker(getattr(pytest.mark, tier))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None]:
    """Restart the `faulthandler_timeout` of pytest for the cleanup

    pytest stops it when a test fails, so a cleanup that hangs after that
    would hang the run. pytest stops this one too, after the cleanup.
    """
    timeout = float(item.config.getini('faulthandler_timeout') or 0)
    if timeout > 0:
        faulthandler.dump_traceback_later(
            timeout,
            file=item.config.stash[fault_handler_stderr_fd_key],
            exit=item.config.getini('faulthandler_exit_on_timeout'),
        )
    return (yield)
