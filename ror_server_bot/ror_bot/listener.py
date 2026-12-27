"""How the emitters of the bot call their listeners."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Listener:
    """A listener as an emitter calls it, which logs its own errors. pyee's
    reports don't say which listener failed.

    pyee still emits the error of a task as `error`, and raises it if nothing
    listens. So the emitter needs a listener for `error` that does nothing.

    Two of them are equal if they are for the same event and function, so the
    emitter can find the one to remove.
    """

    event: str
    function: Callable

    @property
    def name(self) -> str:
        """The name of the function, with its class."""
        try:
            return self.function.__qualname__
        except AttributeError:  # such as a `functools.partial`
            return type(self.function).__qualname__

    def __call__(self, event: object) -> asyncio.Task[None] | None:
        """Call the function, and run a coroutine as a task.

        :param event: The event.
        :return: The task, which the emitter keeps until it's done.
        """
        try:
            result = self.function(event)
            if not asyncio.iscoroutine(result):
                return None
            task = asyncio.create_task(result)
        except Exception as exc:
            self._log_error(exc)
            return None
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self._log_error(error)

    def _log_error(self, error: BaseException) -> None:
        logger.error(
            '[EVENT] error=%r event=%r listener=%r',
            error,
            self.event,
            self.name,
            exc_info=error
        )
