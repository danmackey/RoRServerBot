"""Wire format of the packets. See `docs/protocol.md` for the headers."""

import struct
from dataclasses import FrozenInstanceError

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.models import Packet

# The numbers are the values of `MessageType` in the server's header.
MESSAGE_TYPES: dict[int, MessageType] = {
    1003: MessageType.WRONG_VERSION_LEGACY,
    1025: MessageType.HELLO,
    1026: MessageType.SERVER_FULL,
    1027: MessageType.WRONG_PASSWORD,
    1028: MessageType.WRONG_VERSION,
    1029: MessageType.BANNED,
    1030: MessageType.WELCOME,
    1031: MessageType.SERVER_VERSION,
    1032: MessageType.SERVER_SETTINGS,
    1033: MessageType.USER_INFO,
    1034: MessageType.MASTER_SERVER_INFO,
    1035: MessageType.NET_QUALITY,
    1036: MessageType.GAME_CMD,
    1037: MessageType.USER_JOIN,
    1038: MessageType.USER_LEAVE,
    1039: MessageType.CHAT,
    1040: MessageType.PRIVATE_CHAT,
    1041: MessageType.STREAM_REGISTER,
    1042: MessageType.STREAM_REGISTER_RESULT,
    1043: MessageType.STREAM_UNREGISTER,
    1044: MessageType.STREAM_DATA,
    1045: MessageType.STREAM_DATA_DISCARDABLE,
    1046: MessageType.NO_RANK,
}


def test_every_message_type_has_a_case() -> None:
    assert set(MESSAGE_TYPES) == set(MessageType)


def test_header_size() -> None:
    """The `sizeof` of the header's C struct"""
    assert struct.calcsize(Packet.HEADER_FORMAT) == 16
    assert Packet.HEADER_FORMAT.startswith('<')


@pytest.mark.parametrize(
    ('command', 'message_type'),
    [
        pytest.param(command, message_type, id=message_type.name)
        for command, message_type in MESSAGE_TYPES.items()
    ],
)
def test_pack(command: int, message_type: MessageType) -> None:
    packet = Packet(message_type, source=7, stream_id=10, payload=b'abc')

    assert packet.pack() == struct.pack('<IiII', command, 7, 10, 3) + b'abc'


def test_unknown_type_and_server_source() -> None:
    packet = Packet(9999, source=-1, stream_id=10)

    assert packet.pack() == struct.pack('<IiII', 9999, -1, 10, 0)


@pytest.mark.parametrize('message_type', MessageType)
def test_only_user_info_payloads_are_hidden(
    message_type: MessageType
) -> None:
    # The type of a received packet is a plain number.
    packet = Packet(message_type.value, 7, 10, b'SECRET')

    is_hidden = message_type in (
        MessageType.WELCOME,
        MessageType.USER_INFO,
        MessageType.USER_JOIN,
    )
    assert packet.has_secrets is is_hidden
    assert ('SECRET' not in str(packet)) is is_hidden
    assert ('SECRET' not in repr(packet)) is is_hidden
    assert packet.pack().endswith(b'SECRET')


@pytest.mark.parametrize(('message_type', 'is_cut'), [
    (MessageType.STREAM_DATA, True),
    (MessageType.STREAM_DATA_DISCARDABLE, True),
    (MessageType.CHAT, False),
])
def test_node_data_is_cut(message_type: MessageType, is_cut: bool) -> None:
    fields = b'f' * 52
    # The type of a received packet is a plain number.
    text = str(Packet(message_type.value, 7, 10, fields + b'NODES' * 100))

    assert repr(fields)[:-1] in text
    assert ('NODES' not in text) is is_cut
    assert ('<500 more>' in text) is is_cut


def test_stream_data_without_node_data_is_shown() -> None:
    packet = Packet(MessageType.STREAM_DATA, 7, 10, b'f' * 52)

    assert repr(packet).endswith(f'payload={packet.payload!r})')


def test_packet_is_frozen() -> None:
    packet = Packet(MessageType.CHAT, 7, 10)

    with pytest.raises(FrozenInstanceError):
        packet.payload = b'hello'  # type: ignore[misc]
