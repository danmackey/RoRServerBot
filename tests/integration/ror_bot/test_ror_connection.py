import asyncio

from ror_server_bot.ror_bot import RoRClientEvents
from ror_server_bot.ror_bot.ror_connection import RoRConnection


async def test_event_reaches_async_listener() -> None:
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host='127.0.0.1',
        port=12000,
    )
    received: asyncio.Future[str] = asyncio.Future()

    async def on_chat(message: str) -> None:
        received.set_result(message)

    connection.on(RoRClientEvents.CHAT, on_chat)
    connection._emit(RoRClientEvents.CHAT, 'hello')

    assert await asyncio.wait_for(received, timeout=1) == 'hello'
