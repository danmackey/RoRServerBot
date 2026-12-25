import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import RoRClient
from ror_server_bot.ror_bot.enums import MessageType
from tests.integration.fake_server import connected, FakeRoRServer, Frame


def make_client(server: FakeRoRServer, tries: int = 2) -> RoRClient:
    """A client for the fake server that has not connected"""
    return RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        # Skips validation, which rejects ephemeral ports until #54.
        server=ServerConfig.model_construct(
            host=server.host,
            port=server.port,
        ),
        user=UserConfig(),
        discord_channel_id=0,
        reconnection_interval=0,
        reconnection_tries=tries,
    ))


async def test_retry_after_refused_connection(
    stopped_server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(stopped_server)

    open_connection = asyncio.open_connection
    refusals = 0

    async def start_server_after_refusal(*args: Any, **kwargs: Any) -> Any:
        nonlocal refusals
        try:
            return await open_connection(*args, **kwargs)
        except ConnectionRefusedError:
            refusals += 1
            await stopped_server.start()
            raise

    monkeypatch.setattr(asyncio, 'open_connection', start_server_after_refusal)

    async with connected(client):
        assert client.server.is_connected
        assert refusals == 1


@pytest.mark.parametrize('tries', [1, 3])
async def test_gives_up_after_every_try(
    stopped_server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    tries: int
) -> None:
    open_connection = AsyncMock(wraps=asyncio.open_connection)
    monkeypatch.setattr(asyncio, 'open_connection', open_connection)

    with pytest.raises(ConnectionError, match=f'after {tries} attempts') as e:
        await make_client(stopped_server, tries).__aenter__()

    assert open_connection.await_count == tries
    assert isinstance(e.value.__cause__, ConnectionRefusedError)


async def test_retry_after_timeout(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    open_connection = AsyncMock(
        side_effect=[TimeoutError, await asyncio.open_connection(
            server.host,
            server.port
        )]
    )
    monkeypatch.setattr(asyncio, 'open_connection', open_connection)

    async with connected(make_client(server)) as client:
        assert client.server.is_connected


async def test_rejection_is_not_retried(server: FakeRoRServer) -> None:
    server.user_info_reply = Frame(MessageType.WRONG_PASSWORD)

    async with asyncio.timeout(5):
        with pytest.RaisesGroup(
            pytest.RaisesExc(ConnectionError, match='Wrong password')
        ):
            await make_client(server).__aenter__()

    await server.receive(MessageType.HELLO)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await server.receive(MessageType.HELLO)


async def test_server_cannot_run_commands(server: FakeRoRServer) -> None:
    async with connected(make_client(server)):
        await server.send(Frame(MessageType.CHAT, b'>version', source=-1))
        await server.send(Frame(MessageType.CHAT, b'>ping', source=8))

        # The bot answers in order, so an answer to the server comes first.
        reply = await server.receive(MessageType.CHAT)
        assert reply.payload == b'pong'
