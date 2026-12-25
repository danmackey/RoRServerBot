import struct
from dataclasses import dataclass
from typing import ClassVar

from ror_server_bot.ror_bot.enums import MessageType


@dataclass(frozen=True, repr=False)
class Packet:
    """A RoRnet message: a header and its payload."""

    HEADER_FORMAT: ClassVar[str] = '<IiII'
    """The struct format of the header: type, source, stream id, and the
    size of the payload."""

    type: int
    """The message type. It can be a number that isn't in `MessageType`."""
    source: int
    """The uid of the sender. The server uses -1 for its own messages."""
    stream_id: int
    payload: bytes = b''

    @property
    def has_secrets(self) -> bool:
        """Whether the payload is a `UserInfo`, which holds a user token
        and a password hash. Never log it then."""
        return self.type in (
            MessageType.WELCOME,
            MessageType.USER_INFO,
            MessageType.USER_JOIN,
        )

    def __repr__(self) -> str:
        payload = '<redacted>' if self.has_secrets else repr(self.payload)
        return (
            f'Packet(type={self.type!r}, source={self.source}, '
            f'stream_id={self.stream_id}, payload={payload})'
        )

    def pack(self) -> bytes:
        return struct.pack(
            self.HEADER_FORMAT,
            self.type,
            self.source,
            self.stream_id,
            len(self.payload)
        ) + self.payload
