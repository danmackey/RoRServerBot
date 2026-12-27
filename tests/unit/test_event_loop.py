import asyncio
import socket
import threading
from typing import Any

import pytest

from ror_server_bot.event_loop import BotEventLoop


def test_lookup_returns_the_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    addresses = [(
        socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 12000)
    )]

    def getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
        calls.append((args, kwargs))
        return addresses

    async def look_up() -> list[Any]:
        return await asyncio.get_running_loop().getaddrinfo(
            'some.invalid',
            12000,
            type=socket.SOCK_STREAM
        )

    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)

    assert asyncio.run(look_up(), loop_factory=BotEventLoop) == addresses
    assert calls == [(('some.invalid', 12000), {'type': socket.SOCK_STREAM})]


def test_failed_lookup_reaches_open_connection(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    def getaddrinfo(*_: Any, **__: Any) -> list[Any]:
        raise socket.gaierror('unknown name')

    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)

    with pytest.raises(socket.gaierror, match='unknown name'):
        asyncio.run(
            asyncio.open_connection('some.invalid', 12000),
            loop_factory=BotEventLoop
        )


# Without this, pytest only warns about an error in a thread.
@pytest.mark.filterwarnings('error')
@pytest.mark.parametrize('error', [None, socket.gaierror('too late')])
def test_lookup_can_end_after_it_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: OSError | None
) -> None:
    has_started = threading.Event()
    can_end = threading.Event()
    threads: list[threading.Thread] = []

    def getaddrinfo(*_: Any, **__: Any) -> list[Any]:
        threads.append(threading.current_thread())
        has_started.set()
        can_end.wait()
        if error is not None:
            raise error
        return []

    async def cancel_lookup() -> None:
        task = asyncio.create_task(
            asyncio.open_connection('some.invalid', 12000)
        )
        while not has_started.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)

    # This would hang if the loop waited for the lookup.
    asyncio.run(cancel_lookup(), loop_factory=BotEventLoop)
    can_end.set()
    threads[0].join()

    assert not caplog.records
