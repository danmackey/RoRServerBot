"""Keeps the bot on a server, and reconnects it after a drop."""

import asyncio
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import auto, StrEnum
from pathlib import Path

from pyee.asyncio import AsyncIOEventEmitter

from ror_server_bot.config import RoRClientConfig
from ror_server_bot.log import log_client

from .events import ListenerResult
from .ror_client import RoRClient
from .ror_connection import ConnectionRejectedError, ServerFullError

logger = logging.getLogger(__name__)

STABLE_CONNECTION_SEC = 60.0
"""How long a connection has to last to end a row of failures."""

MIN_RETRY_DELAY_SEC = 1
"""The shortest wait, so that an interval of 0 can't flood the server."""

MAX_RETRY_DELAY_SEC = 300
"""Where the wait stops growing, unless the interval itself is longer."""

SERVER_FULL_DELAY_SEC = 60
"""The shortest wait after the server was full."""

RETRY_JITTER = 0.25
"""The most that the jitter adds, as a share of the wait."""

_STATE_EVENT = 'supervisor_state'


class SupervisorState(StrEnum):
    """What a supervisor is doing."""
    CONNECTING = auto()
    CONNECTED = auto()
    RECONNECTING = auto()
    """Waiting for the next attempt."""
    STOPPED = auto()


@dataclass(frozen=True)
class SupervisorStateEvent:
    """The state of a supervisor changed."""

    state: SupervisorState
    reason: str | None = None
    """Why the bot isn't connected, or None if nothing went wrong. It can
    quote the server."""


def get_retry_delay(
    interval: float,
    failures: int,
    *,
    is_server_full: bool = False
) -> float:
    """Get the time to wait before the next attempt. It doubles with each
    failure, and has jitter so that several bots don't return at once.

    :param interval: The wait after the first failure, in seconds.
    :param failures: The number of failures in a row. It's 0 after a stable
    connection.
    :param is_server_full: Whether the server was full.
    :return: The wait in seconds.
    """
    delay = max(interval, MIN_RETRY_DELAY_SEC)
    if delay < MAX_RETRY_DELAY_SEC:
        delay = min(delay * 2 ** max(failures - 1, 0), MAX_RETRY_DELAY_SEC)
    if is_server_full:
        delay = max(delay, SERVER_FULL_DELAY_SEC)
    return delay * random.uniform(1, 1 + RETRY_JITTER)  # noqa: S311


def _get_connection_error(error: OSError | ExceptionGroup) -> OSError | None:
    """Find out why a connection ended.

    :param error: The error from connecting, or the errors of the
    connection's tasks.
    :return: The rejection if there is one, or else the first error. `None`
    if any of the errors has nothing to do with the connection.
    """
    if isinstance(error, OSError):
        return error

    errors = [exc for exc in error.exceptions if isinstance(exc, OSError)]
    if len(errors) < len(error.exceptions):
        return None
    for exc in errors:
        if isinstance(exc, ConnectionRejectedError):
            return exc
    return errors[0]


class ClientSupervisor:
    """Runs the client of one server, and reconnects it until the server
    rejects it or too many attempts in a row fail."""

    def __init__(
        self,
        client_config: RoRClientConfig,
        recordings_folder: Path
    ) -> None:
        """Create a supervisor, without connecting yet.

        :param client_config: The configuration of the client.
        :param recordings_folder: The folder of the recordings.
        """
        # The client logs the listeners that it adds.
        with log_client(client_config.id):
            self.client = RoRClient(client_config, recordings_folder)
            """The client. It stays the same for every connection, and so do
            the listeners on its `server`."""

        self._interval = client_config.reconnection_interval
        self._max_failures = client_config.reconnection_tries

        self._state = SupervisorState.STOPPED
        # Closing a connection cancels the listeners of its own emitter.
        self._event_emitter = AsyncIOEventEmitter()
        self._event_emitter.add_listener('error', self._on_listener_error)

    @property
    def state(self) -> SupervisorState:
        """What the supervisor is doing."""
        return self._state

    def on_state_change(
        self,
        listener: Callable[[SupervisorStateEvent], ListenerResult]
    ) -> None:
        """Call a listener each time the state changes.

        :param listener: The listener. A coroutine runs as a task.
        """
        self._event_emitter.add_listener(_STATE_EVENT, listener)

    async def run(self) -> None:
        """Stay connected to the server. This returns when the bot gives up
        or the server rejects it for good. To disconnect, cancel it.

        It also returns after an unexpected error, which it logs, so that the
        clients of other servers keep running.
        """
        with log_client(self.client.id):
            reason: str | None = None
            try:
                reason = await self._run()
            except Exception as exc:
                reason = repr(exc)
                logger.exception(
                    'The client of %s stopped after an unexpected error',
                    self.client.server.address
                )
            finally:
                self._set_state(SupervisorState.STOPPED, reason)

    async def _run(self) -> str:
        """Connect again and again.

        :return: Why the supervisor stopped.
        """
        address = self.client.server.address
        failures = 0

        while True:
            connected_at: float | None = None
            self._set_state(SupervisorState.CONNECTING)
            try:
                async with self.client:
                    connected_at = time.monotonic()
                    logger.info('Connected to RoR server: %s', address)
                    self._set_state(SupervisorState.CONNECTED)
                    # The connection cancels this when it ends.
                    await asyncio.get_running_loop().create_future()
            except (OSError, ExceptionGroup) as exc:
                error = _get_connection_error(exc)
                if error is None:
                    raise

            is_server_full = isinstance(error, ServerFullError)
            is_rejected = isinstance(error, ConnectionRejectedError)
            # The connection logs a rejection and a drop by itself.
            if connected_at is None and not is_rejected:
                logger.warning('Could not connect to %s: %a', address, error)

            if is_rejected and not is_server_full:
                logger.info('Not reconnecting to %s', address)
                return str(error)

            if (
                connected_at is not None
                and time.monotonic() - connected_at >= STABLE_CONNECTION_SEC
            ):
                failures = 0
            else:
                failures += 1

            # With a limit of 0, this is never true.
            if failures == self._max_failures > 0:
                logger.error(
                    'Gave up on %s after %d failures in a row: %a',
                    address,
                    failures,
                    error
                )
                return str(error) or repr(error)

            delay = get_retry_delay(
                self._interval,
                failures,
                is_server_full=is_server_full
            )
            logger.info(
                'Reconnecting to %s in %.0f seconds, after %d failures in a '
                'row',
                address,
                delay,
                failures
            )
            self._set_state(
                SupervisorState.RECONNECTING,
                str(error) or repr(error)
            )
            await asyncio.sleep(delay)

    def _set_state(
        self,
        state: SupervisorState,
        reason: str | None = None
    ) -> None:
        """Change the state and tell the listeners.

        :param state: The new state.
        :param reason: Why the bot isn't connected.
        """
        self._state = state
        logger.debug(
            '[EMIT] event=%r address=%s state=%s reason=%a',
            _STATE_EVENT,
            self.client.server.address,
            state,
            reason
        )
        self._event_emitter.emit(
            _STATE_EVENT,
            SupervisorStateEvent(state, reason)
        )

    def _on_listener_error(self, error: Exception) -> None:
        """Log the error of a listener, which must not end the connection.

        :param error: The error that the listener raised.
        """
        logger.error('[EVENT] error=%r', error, exc_info=error)
