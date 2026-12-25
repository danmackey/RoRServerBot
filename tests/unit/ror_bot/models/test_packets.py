"""Wire format of the packets. See `docs/protocol.md` for the headers."""

import struct

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.models import (
    BannedPacket,
    ChatPacket,
    GameCmdPacket,
    HelloPacket,
    MasterServerInfoPacket,
    NetQualityPacket,
    NoRankPacket,
    packet_factory,
    PrivateChatPacket,
    ServerFullPacket,
    ServerSettingsPacket,
    ServerVersionPacket,
    StreamDataDiscardablePacket,
    StreamDataPacket,
    StreamRegisterPacket,
    StreamRegisterResultPacket,
    StreamUnregisterPacket,
    UnknownPacket,
    UserInfoPacket,
    UserJoinPacket,
    UserLeavePacket,
    WelcomePacket,
    WrongPasswordPacket,
    WrongVersionLegacyPacket,
    WrongVersionPacket,
)
from ror_server_bot.ror_bot.models.packets import BasePacket

# The numbers are the values of `MessageType` in the server's header.
PACKETS: dict[int, tuple[MessageType, type[BasePacket]]] = {
    1003: (MessageType.WRONG_VERSION_LEGACY, WrongVersionLegacyPacket),
    1025: (MessageType.HELLO, HelloPacket),
    1026: (MessageType.SERVER_FULL, ServerFullPacket),
    1027: (MessageType.WRONG_PASSWORD, WrongPasswordPacket),
    1028: (MessageType.WRONG_VERSION, WrongVersionPacket),
    1029: (MessageType.BANNED, BannedPacket),
    1030: (MessageType.WELCOME, WelcomePacket),
    1031: (MessageType.SERVER_VERSION, ServerVersionPacket),
    1032: (MessageType.SERVER_SETTINGS, ServerSettingsPacket),
    1033: (MessageType.USER_INFO, UserInfoPacket),
    1034: (MessageType.MASTER_SERVER_INFO, MasterServerInfoPacket),
    1035: (MessageType.NET_QUALITY, NetQualityPacket),
    1036: (MessageType.GAME_CMD, GameCmdPacket),
    1037: (MessageType.USER_JOIN, UserJoinPacket),
    1038: (MessageType.USER_LEAVE, UserLeavePacket),
    1039: (MessageType.CHAT, ChatPacket),
    1040: (MessageType.PRIVATE_CHAT, PrivateChatPacket),
    1041: (MessageType.STREAM_REGISTER, StreamRegisterPacket),
    1042: (MessageType.STREAM_REGISTER_RESULT, StreamRegisterResultPacket),
    1043: (MessageType.STREAM_UNREGISTER, StreamUnregisterPacket),
    1044: (MessageType.STREAM_DATA, StreamDataPacket),
    1045: (MessageType.STREAM_DATA_DISCARDABLE, StreamDataDiscardablePacket),
    1046: (MessageType.NO_RANK, NoRankPacket),
}


def test_every_message_type_has_a_case() -> None:
    assert set(PACKETS) == set(MessageType)


@pytest.mark.parametrize(
    ('command', 'message_type', 'packet_class'),
    [
        pytest.param(command, message_type, packet_class, id=message_type.name)
        for command, (message_type, packet_class) in PACKETS.items()
    ],
)
def test_packet_factory(
    command: int,
    message_type: MessageType,
    packet_class: type[BasePacket],
) -> None:
    packet = packet_factory(command, source=7, stream_id=10, size=3)

    assert type(packet) is packet_class
    assert packet.type is message_type
    assert packet.pack() == struct.pack('<IiII', command, 7, 10, 3)


def test_packet_factory_accepts_unknown_type() -> None:
    packet = packet_factory(9999, source=-1, stream_id=10, size=3)

    assert type(packet) is UnknownPacket
    assert packet.pack() == struct.pack('<IiII', 9999, -1, 10, 3)


@pytest.mark.parametrize('message_type', MessageType)
def test_only_user_info_payloads_are_hidden(
    message_type: MessageType
) -> None:
    packet = packet_factory(message_type, source=7, stream_id=10, size=6)
    packet.payload = b'SECRET'

    is_hidden = message_type in (
        MessageType.WELCOME,
        MessageType.USER_INFO,
        MessageType.USER_JOIN,
    )
    assert ('SECRET' not in str(packet)) is is_hidden
    assert ('SECRET' not in repr(packet)) is is_hidden
    assert packet.pack().endswith(b'SECRET')


def test_payload_follows_header() -> None:
    packet = ChatPacket(
        type=MessageType.CHAT,
        source=7,
        stream_id=10,
        size=5,
        payload=b'hello',
    )
    assert packet.pack() == struct.pack('<IiII5s', 1039, 7, 10, 5, b'hello')
