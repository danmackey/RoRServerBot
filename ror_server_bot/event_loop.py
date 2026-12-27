"""The event loop that the bot runs on."""

import asyncio
import contextlib
import socket
import threading
from collections.abc import Callable
from functools import partial
from typing import Any


class BotEventLoop(asyncio.EventLoop):
    """The default event loop, except that a name lookup that gets no answer
    can't hold up the exit.

    asyncio looks names up in the threads of an executor, and `asyncio.run`
    waits for those threads. A lookup can't be interrupted, so that can take
    as long as the timeout of the system's resolver.
    """

    async def getaddrinfo(self, *args: Any, **kwargs: Any) -> list[Any]:
        """Look a name up in a daemon thread, which nothing waits for when
        the bot exits. `asyncio.open_connection` calls this.

        :param args: The arguments of `socket.getaddrinfo`.
        :param kwargs: The keyword arguments of `socket.getaddrinfo`.
        :return: The addresses.
        :raises OSError: If the lookup fails.
        """
        future: asyncio.Future[list[Any]] = self.create_future()

        def finish(set_outcome: Callable[[], None]) -> None:
            if not future.cancelled():
                set_outcome()

        def look_up() -> None:
            set_outcome: Callable[[], None]
            try:
                addresses = socket.getaddrinfo(*args, **kwargs)
            except Exception as exc:
                set_outcome = partial(future.set_exception, exc)
            else:
                set_outcome = partial(future.set_result, addresses)
            # The loop is closed if the bot has stopped in the meantime.
            with contextlib.suppress(RuntimeError):
                self.call_soon_threadsafe(finish, set_outcome)

        threading.Thread(target=look_up, name='lookup', daemon=True).start()
        return await future
