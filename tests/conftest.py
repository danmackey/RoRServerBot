from pathlib import Path
from unittest.mock import patch

import pytest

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
