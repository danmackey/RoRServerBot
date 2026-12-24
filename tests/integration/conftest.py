from collections.abc import AsyncIterator

import pytest

from tests.integration.fake_server import FakeRoRServer


@pytest.fixture
async def stopped_server() -> AsyncIterator[FakeRoRServer]:
    """A fake RoR server that refuses connections until it is started"""
    server = FakeRoRServer()
    yield server
    await server.stop()


@pytest.fixture
async def server(stopped_server: FakeRoRServer) -> FakeRoRServer:
    """A fake RoR server that accepts connections"""
    await stopped_server.start()
    return stopped_server
