import asyncio
from typing import Any

import pytest

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import RoRClient
from tests.integration.fake_server import connected, FakeRoRServer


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
    client = RoRClient(RoRClientConfig(
        id='test',
        enabled=True,
        # Skips validation, which rejects ephemeral ports until #54.
        server=ServerConfig.model_construct(
            host=stopped_server.host,
            port=stopped_server.port,
        ),
        user=UserConfig(),
        discord_channel_id=0,
        reconnection_interval=0,
        reconnection_tries=2,
    ))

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
