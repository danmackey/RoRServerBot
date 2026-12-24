"""How the reader loop handles the server's handshake rejections"""

import asyncio
import struct

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.ror_connection import RoRConnection


@pytest.mark.parametrize(
    ('message_type', 'reason'),
    [
        pytest.param(message_type, reason, id=message_type.name)
        for message_type, reason in (
            (MessageType.SERVER_FULL, 'Server is full'),
            (MessageType.WRONG_PASSWORD, 'Wrong password'),
            (MessageType.WRONG_VERSION, 'Wrong version'),
            (MessageType.WRONG_VERSION_LEGACY, 'Wrong version'),
            (MessageType.BANNED, 'RoR Client is banned'),
            (MessageType.NO_RANK, 'Server requires a ranked user token'),
        )
    ],
)
async def test_rejection_gives_reason(
    message_type: MessageType,
    reason: str,
) -> None:
    connection = RoRConnection(
        username='bot',
        user_token='',
        password='',
        host='127.0.0.1',
        port=12000,
    )
    connection._reader = asyncio.StreamReader()
    # The server sends rejections without a payload.
    connection._reader.feed_data(struct.pack('<IiII', message_type, 0, 0, 0))
    connection._reader.feed_eof()

    with pytest.raises(ConnectionError, match=f'^{reason}$'):
        await connection._RoRConnection__reader_loop()  # type: ignore[attr-defined]
