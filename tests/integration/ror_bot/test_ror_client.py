import asyncio
from typing import Any

import pytest

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import RoRClient
from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.ror_connection import ConnectionRejectedError
from tests.integration.fake_server import connected, FakeRoRServer, Frame


def make_client(server: FakeRoRServer) -> RoRClient:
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
        reconnection_tries=2,
    ))


@pytest.mark.xfail(
    strict=True,
    reason='P1-5 (#22): the second attempt enters the same task group again',
    raises=pytest.RaisesExc(
        RuntimeError,
        match='has already been entered'
    ),
)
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


async def test_rejection_is_not_retried(server: FakeRoRServer) -> None:
    server.hello_reply = Frame(MessageType.WRONG_VERSION)

    with pytest.raises(ConnectionRejectedError, match='Wrong version'):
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
