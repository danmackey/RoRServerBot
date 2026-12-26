import asyncio
import logging
import struct
from dataclasses import dataclass

from pydantic import ValidationError

from .models import Packet

logger = logging.getLogger(__name__)

SUMMARY_INTERVAL = 5.0
"""The time, in seconds, between two log lines about the same source and
message type."""

MAX_REASON_LENGTH = 200


@dataclass
class _Failures:
    """The failures of one source and message type since the last line."""

    timer: asyncio.TimerHandle
    last_time: float
    """When the last failure was, on the event loop's clock."""
    count: int = 0


class UnreadablePacketLog:
    """Logs the packets with a payload that the bot can't read, with a limit
    on how often.

    A player can send these as fast as the server accepts them. So for each
    source and message type, only the first is logged, and then the number of
    the others in each interval.
    """

    def __init__(self) -> None:
        self._failures: dict[tuple[int, int], _Failures] = {}

    def add(self, packet: Packet, error: struct.error | ValueError) -> None:
        """Log a packet, or count it if its source had one recently.

        :param packet: The packet that was skipped.
        :param error: Why its payload can't be read.
        """
        key = (packet.source, packet.type)
        now = asyncio.get_running_loop().time()
        failures = self._failures.get(key)
        if failures is not None:
            if now - failures.last_time < SUMMARY_INTERVAL:
                failures.last_time = now
                failures.count += 1
                return
            # The source was quiet for long enough to start again. The last
            # summary covers its earlier failures.
            failures.timer.cancel()

        self._failures[key] = _Failures(self._start_timer(key), now)
        # The reason can quote the payload, so escape it.
        logger.warning(
            '[PCKT] Skipped unreadable type=%d uid=%d sid=%d size=%d: %a',
            packet.type,
            packet.source,
            packet.stream_id,
            len(packet.payload),
            _get_reason(error)
        )

    def close(self) -> None:
        """Log the failures that no line covers yet, and stop the timers."""
        for key, failures in self._failures.items():
            failures.timer.cancel()
            self._log_summary(key, failures)
        self._failures.clear()

    def _start_timer(self, key: tuple[int, int]) -> asyncio.TimerHandle:
        return asyncio.get_running_loop().call_later(
            SUMMARY_INTERVAL,
            self._end_interval,
            key
        )

    def _end_interval(self, key: tuple[int, int]) -> None:
        failures = self._failures.pop(key)
        if failures.count:
            self._log_summary(key, failures)
            self._failures[key] = _Failures(
                self._start_timer(key),
                failures.last_time
            )

    @staticmethod
    def _log_summary(key: tuple[int, int], failures: _Failures) -> None:
        if failures.count:
            source, message_type = key
            logger.warning(
                '[PCKT] Skipped %d more unreadable type=%d uid=%d',
                failures.count,
                message_type,
                source
            )


def _get_reason(error: struct.error | ValueError) -> str:
    """Describe an error in a few words. For a validation error, this leaves
    out the input, which can be secret.

    :param error: The error.
    :return: The description, which is cut if it's too long.
    """
    if isinstance(error, ValidationError):
        reason = '; '.join(
            f'{".".join(map(str, detail["loc"]))}: {detail["msg"]}'
            for detail in error.errors(include_url=False, include_input=False)
        )
    else:
        reason = str(error)
    return reason[:MAX_REASON_LENGTH]
