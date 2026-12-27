"""What the tests of a client and its supervisor share"""

import logging
from pathlib import Path
from typing import Any

import pytest

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.ror_bot import RoRClient
from ror_server_bot.ror_bot.enums import AuthStatus, MessageType
from ror_server_bot.ror_bot.models import UserInfo
from tests.integration.fake_server import FakeRoRServer, Frame

NO_RECORDINGS = Path('missing', 'recordings')
"""A folder that doesn't exist, for the tests that don't save recordings"""


def get_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Get what the bot logged at `ERROR`"""
    return [
        record.message for record in caplog.records
        if record.levelno == logging.ERROR
    ]


def make_config(
    server: FakeRoRServer,
    tries: int = 2,
    prefix: str = '>',
    client_id: str = 'test',
    **fields: Any
) -> RoRClientConfig:
    """A config for the fake server"""
    return RoRClientConfig(
        id=client_id,
        enabled=True,
        # Skips validation, which rejects ephemeral ports until #54.
        server=ServerConfig.model_construct(
            host=server.host,
            port=server.port,
        ),
        user=UserConfig(),
        discord_channel_id=0,
        command_prefix=prefix,
        reconnection_interval=0,
        reconnection_tries=tries,
        **fields,
    )


def make_client(
    server: FakeRoRServer,
    recordings_folder: Path = NO_RECORDINGS,
    **fields: Any
) -> RoRClient:
    """A client for the fake server that has not connected"""
    return RoRClient(make_config(server, **fields), recordings_folder)


def make_player(
    username: str = 'player',
    auth: AuthStatus = AuthStatus.NONE
) -> UserInfo:
    """A player with user id 8"""
    return UserInfo(
        unique_id=8,
        auth_status=auth,
        username=username,
        user_token='',
        server_password='',
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    )


async def ask(server: FakeRoRServer, uid: int, command: bytes) -> bytes:
    """Send a command and get the next message from the bot"""
    await server.send(Frame(MessageType.CHAT, command, uid))
    return (await server.receive(MessageType.CHAT)).payload
