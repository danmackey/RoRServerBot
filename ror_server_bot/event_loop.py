"""The event loop that the bot runs on."""

import asyncio
import concurrent.futures
import socket
import threading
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
        lookup: concurrent.futures.Future[list[Any]] = (
            concurrent.futures.Future()
        )

        def look_up() -> None:
            # From here on, cancelling the task can't cancel `lookup`, so
            # setting its result is safe.
            if not lookup.set_running_or_notify_cancel():
                return
            try:
                addresses = socket.getaddrinfo(*args, **kwargs)
            except Exception as exc:
                lookup.set_exception(exc)
            else:
                lookup.set_result(addresses)

        threading.Thread(target=look_up, name='lookup', daemon=True).start()
        return await asyncio.wrap_future(lookup, loop=self)
