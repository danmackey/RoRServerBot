import asyncio

import pytest

from ror_server_bot.ror_bot import RoRClientEvents
from ror_server_bot.ror_bot.ror_connection import RoRConnection


@pytest.fixture
def connection() -> RoRConnection:
    """A connection that has not been opened"""
    return RoRConnection(
        username='bot',
        user_token='',
        password='',
        host='127.0.0.1',
        port=12000,
    )


async def test_event_reaches_async_listener(
    connection: RoRConnection
) -> None:
    received: asyncio.Future[str] = asyncio.Future()

    async def on_chat(message: str) -> None:
        received.set_result(message)

    connection.on(RoRClientEvents.CHAT, on_chat)
    connection._emit(RoRClientEvents.CHAT, 'hello')

    assert await asyncio.wait_for(received, timeout=1) == 'hello'


async def test_event_reaches_decorated_listener(
    connection: RoRConnection
) -> None:
    received: asyncio.Future[str] = asyncio.Future()

    @connection.on(RoRClientEvents.CHAT)
    async def on_chat(message: str) -> None:
        received.set_result(message)

    connection._emit(RoRClientEvents.CHAT, 'hello')

    assert await asyncio.wait_for(received, timeout=1) == 'hello'

    # A listener can remove itself by its decorated name.
    connection.remove_listener(RoRClientEvents.CHAT, on_chat)
