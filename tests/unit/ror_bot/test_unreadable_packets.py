"""How often the packets that the bot can't read are logged"""

import asyncio
import logging
import struct

import pytest
from pydantic import ValidationError

from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.models import CharacterPositionStreamData, Packet
from ror_server_bot.ror_bot.unreadable_packets import (
    SUMMARY_INTERVAL,
    UnreadablePacketLog,
)


class Clock:
    """The event loop's time, which moves only when a test advances it"""

    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    async def advance(self, seconds: float) -> None:
        """Move the time forward, and run the timers that are then due"""
        self.now += seconds
        # The loop queues the due timers behind this task, so they have run
        # only when it gets its second turn.
        await asyncio.sleep(0)
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
async def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Stop the time, so that a slow machine can't end an interval"""
    clock = Clock()
    monkeypatch.setattr(asyncio.get_running_loop(), 'time', clock.time)
    return clock


def make_packet(
    source: int = 8,
    message_type: MessageType = MessageType.STREAM_DATA
) -> Packet:
    return Packet(message_type, source, 3, b'x')


async def test_first_failure_is_logged_and_others_are_summarized(
    clock: Clock,
    caplog: pytest.LogCaptureFixture
) -> None:
    log = UnreadablePacketLog()

    log.add(make_packet(), ValueError('Bad'))
    data = int(MessageType.STREAM_DATA)
    first = f"[PCKT] Skipped unreadable type={data} uid=8 sid=3 size=1: 'Bad'"
    assert caplog.messages == [first]

    await clock.advance(SUMMARY_INTERVAL / 2)
    log.add(make_packet(), ValueError('Bad'))
    log.add(make_packet(), ValueError('Bad'))
    assert caplog.messages == [first]

    await clock.advance(SUMMARY_INTERVAL / 2)
    summary = f'[PCKT] Skipped 2 more unreadable type={data} uid=8'
    assert caplog.messages == [first, summary]

    # The next interval has started, so this one is only counted.
    log.add(make_packet(), ValueError('Bad'))
    assert caplog.messages == [first, summary]
    log.close()


async def test_failure_after_a_quiet_interval_is_logged_at_once(
    clock: Clock,
    caplog: pytest.LogCaptureFixture
) -> None:
    log = UnreadablePacketLog()

    log.add(make_packet(), ValueError('Old'))
    await clock.advance(SUMMARY_INTERVAL * 2)
    log.add(make_packet(), ValueError('New'))
    log.close()

    assert [message[-5:] for message in caplog.messages] == ["'Old'", "'New'"]


async def test_quiet_time_starts_at_the_last_failure(
    clock: Clock,
    caplog: pytest.LogCaptureFixture
) -> None:
    log = UnreadablePacketLog()

    log.add(make_packet(), ValueError('Old'))
    log.add(make_packet(), ValueError('Old'))
    await clock.advance(SUMMARY_INTERVAL)
    assert len(caplog.messages) == 2
    # The interval that the summary started is still open.
    await clock.advance(SUMMARY_INTERVAL / 2)
    log.add(make_packet(), ValueError('New'))
    assert len(caplog.messages) == 3
    assert caplog.messages[2].endswith("'New'")

    # The old interval would end now, but the new one has replaced it.
    await clock.advance(SUMMARY_INTERVAL / 2)
    log.add(make_packet(), ValueError('New'))
    assert len(caplog.messages) == 3
    log.close()


async def test_other_stream_ids_do_not_add_lines(
    caplog: pytest.LogCaptureFixture
) -> None:
    log = UnreadablePacketLog()

    for stream_id in range(100):
        log.add(
            Packet(MessageType.STREAM_REGISTER, 8, stream_id),
            ValueError('Bad')
        )
    log.close()

    assert len(caplog.messages) == 2


async def test_failures_are_counted_per_source_and_type(
    caplog: pytest.LogCaptureFixture
) -> None:
    log = UnreadablePacketLog()

    for packet in (
        make_packet(),
        make_packet(source=9),
        make_packet(message_type=MessageType.CHAT),
    ):
        log.add(packet, ValueError('Bad'))
    log.close()

    assert len(caplog.messages) == 3


async def test_close_logs_what_is_left_and_stops_the_timers(
    clock: Clock,
    caplog: pytest.LogCaptureFixture
) -> None:
    log = UnreadablePacketLog()
    log.add(make_packet(), ValueError('Bad'))
    log.add(make_packet(), ValueError('Bad'))

    log.close()

    assert len(caplog.messages) == 2
    assert 'Skipped 1 more' in caplog.messages[1]
    await clock.advance(SUMMARY_INTERVAL * 2)
    log.close()
    assert len(caplog.messages) == 2


async def test_reason_is_one_short_line_without_values(
    caplog: pytest.LogCaptureFixture
) -> None:
    payload = struct.pack('<i5f10s', 0, 0, 0, 0, 0, 0, b'SECRET')
    with pytest.raises(ValidationError, match='SECRET') as exc_info:
        CharacterPositionStreamData.from_bytes(payload)
    log = UnreadablePacketLog()

    log.add(make_packet(message_type=MessageType.CHAT), exc_info.value)
    log.add(make_packet(), ValueError('Fake\nline ' + 'x' * 10_000))
    log.close()

    invalid_line, long_line = caplog.messages
    assert 'animation_mode: Input should be' in invalid_line
    assert 'SECRET' not in invalid_line
    assert r'Fake\nline' in long_line
    for record in caplog.records:
        assert record.levelno == logging.WARNING
        assert record.exc_info is None
        assert '\n' not in record.message
        assert len(record.message) < 300
