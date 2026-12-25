import struct
from datetime import datetime
from typing import Annotated, ClassVar, Literal

from pydantic import Field, TypeAdapter

from ror_server_bot.ror_bot.enums import MessageType

from .messages import Message


class BasePacket(Message):
    STRUCT_FORMAT: ClassVar[str] = '<IiII'
    """The struct format of the packet header.
    ```
    I: type
    i: source
    I: stream_id
    I: size
    ```
    """

    type: int
    source: int
    """The uid of the sender. The server uses -1 for its own messages."""
    stream_id: int
    size: int = 0
    payload: bytes = Field(default=b'')

    time: datetime = Field(default_factory=datetime.now)

    def pack(self) -> bytes:
        return struct.pack(
            self.STRUCT_FORMAT,
            self.type,
            self.source,
            self.stream_id,
            self.size
        ) + self.payload


class UserInfoPayloadPacket(BasePacket):
    """A packet whose payload is a `UserInfo`. The payload holds a user
    token and a password hash, so never log it."""

    payload: bytes = Field(default=b'', repr=False)


class HelloPacket(BasePacket):
    type: Literal[MessageType.HELLO]


class WelcomePacket(UserInfoPayloadPacket):
    type: Literal[MessageType.WELCOME]


class ServerFullPacket(BasePacket):
    type: Literal[MessageType.SERVER_FULL]


class WrongPasswordPacket(BasePacket):
    type: Literal[MessageType.WRONG_PASSWORD]


class WrongVersionPacket(BasePacket):
    type: Literal[MessageType.WRONG_VERSION]


class BannedPacket(BasePacket):
    type: Literal[MessageType.BANNED]


class ServerVersionPacket(BasePacket):
    type: Literal[MessageType.SERVER_VERSION]


class ServerSettingsPacket(BasePacket):
    type: Literal[MessageType.SERVER_SETTINGS]


class UserInfoPacket(UserInfoPayloadPacket):
    type: Literal[MessageType.USER_INFO]


class MasterServerInfoPacket(BasePacket):
    type: Literal[MessageType.MASTER_SERVER_INFO]


class NetQualityPacket(BasePacket):
    type: Literal[MessageType.NET_QUALITY]


class GameCmdPacket(BasePacket):
    type: Literal[MessageType.GAME_CMD]


class UserJoinPacket(UserInfoPayloadPacket):
    type: Literal[MessageType.USER_JOIN]


class UserLeavePacket(BasePacket):
    type: Literal[MessageType.USER_LEAVE]


class ChatPacket(BasePacket):
    type: Literal[MessageType.CHAT]


class PrivateChatPacket(BasePacket):
    type: Literal[MessageType.PRIVATE_CHAT]


class StreamRegisterPacket(BasePacket):
    type: Literal[MessageType.STREAM_REGISTER]


class StreamRegisterResultPacket(BasePacket):
    type: Literal[MessageType.STREAM_REGISTER_RESULT]


class StreamUnregisterPacket(BasePacket):
    type: Literal[MessageType.STREAM_UNREGISTER]


class StreamDataPacket(BasePacket):
    type: Literal[MessageType.STREAM_DATA]


class StreamDataDiscardablePacket(BasePacket):
    type: Literal[MessageType.STREAM_DATA_DISCARDABLE]


class NoRankPacket(BasePacket):
    type: Literal[MessageType.NO_RANK]


class WrongVersionLegacyPacket(BasePacket):
    type: Literal[MessageType.WRONG_VERSION_LEGACY]


class UnknownPacket(BasePacket):
    """A packet with a type that isn't in `MessageType`."""


Packet = Annotated[
    HelloPacket
    | WelcomePacket
    | ServerFullPacket
    | WrongPasswordPacket
    | WrongVersionPacket
    | BannedPacket
    | ServerVersionPacket
    | ServerSettingsPacket
    | UserInfoPacket
    | MasterServerInfoPacket
    | NetQualityPacket
    | GameCmdPacket
    | UserJoinPacket
    | UserLeavePacket
    | ChatPacket
    | PrivateChatPacket
    | StreamRegisterPacket
    | StreamRegisterResultPacket
    | StreamUnregisterPacket
    | StreamDataPacket
    | StreamDataDiscardablePacket
    | NoRankPacket
    | WrongVersionLegacyPacket,
    Field(discriminator='type')
]

PacketValidator = TypeAdapter(Packet)


def packet_factory(
    message_type: int,
    source: int,
    stream_id: int,
    size: int
) -> Packet | UnknownPacket:
    """Creates a packet without its payload from the header fields.

    :param message_type: The message type, which can be unknown.
    :param source: The uid of the sender.
    :param stream_id: The stream id.
    :param size: The size of the payload.
    :return: The packet, or an `UnknownPacket` if the type is unknown.
    """
    if message_type not in MessageType:
        return UnknownPacket(
            type=message_type,
            source=source,
            stream_id=stream_id,
            size=size
        )

    packet = PacketValidator.validate_python({
        'type': message_type,
        'source': source,
        'stream_id': stream_id,
        'size': size
    })
    if not isinstance(packet, BasePacket):
        raise ValueError('Invalid packet type')
    return packet
