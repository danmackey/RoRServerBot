import random

import pytest

from ror_server_bot.ror_bot.ror_connection import (
    ConnectionRejectedError,
    ServerFullError,
)
from ror_server_bot.ror_bot.supervisor import (
    _get_connection_error,
    get_retry_delay,
)


@pytest.fixture
def _no_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(random, 'uniform', lambda low, _: low)


@pytest.mark.usefixtures('_no_jitter')
@pytest.mark.parametrize(('interval', 'expected'), [
    (5, [5, 5, 10, 20, 40, 80, 160, 300, 300]),
    (0, [1, 1, 2, 4, 8, 16, 32, 64, 128]),
    (600, [600] * 9),
])
def test_delay_doubles_up_to_the_cap(
    interval: int,
    expected: list[int]
) -> None:
    assert [get_retry_delay(interval, n) for n in range(9)] == expected


@pytest.mark.usefixtures('_no_jitter')
@pytest.mark.parametrize(('failures', 'expected'), [(1, 60), (6, 160)])
def test_delay_of_a_full_server(failures: int, expected: int) -> None:
    assert get_retry_delay(5, failures, is_server_full=True) == expected


def test_delay_has_jitter() -> None:
    delays = {get_retry_delay(100, 1) for _ in range(50)}
    assert len(delays) > 1
    assert all(100 <= delay <= 125 for delay in delays)


def test_delay_after_many_failures() -> None:
    assert 300 <= get_retry_delay(5, 100_000) <= 375


def test_rejection_is_the_cause_of_a_drop() -> None:
    rejection = ServerFullError()
    group = ExceptionGroup('', [BrokenPipeError(), rejection])
    assert _get_connection_error(group) is rejection


def test_first_error_is_the_cause_of_a_drop() -> None:
    first = ConnectionResetError()
    group = ExceptionGroup('', [first, BrokenPipeError()])
    assert _get_connection_error(group) is first


def test_other_errors_are_not_a_drop() -> None:
    group = ExceptionGroup('', [ConnectionRejectedError(), KeyError()])
    assert _get_connection_error(group) is None
