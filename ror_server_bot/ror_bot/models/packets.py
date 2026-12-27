import struct
from dataclasses import dataclass
from typing import ClassVar

from ror_server_bot.ror_bot.enums import MessageType

from .messages import ActorStreamData


@dataclass(frozen=True, repr=False)
class Packet:
    """A RoRnet message: a header and its payload."""

    HEADER_FORMAT: ClassVar[str] = '<IiII'
    """The type, the source, the stream id, and the payload's size."""

    type: int
    """The message type. It can be a number that isn't in `MessageType`."""
    source: int
    """The uid of the sender. The server uses -1 for its own messages."""
    stream_id: int
    payload: bytes = b''

    @property
    def has_secrets(self) -> bool:
        """Whether the payload is a `UserInfo`. Never log its secrets."""
        return self.type in (
            MessageType.WELCOME,
            MessageType.USER_INFO,
            MessageType.USER_JOIN,
        )

    def __repr__(self) -> str:
        # A vehicle's node data is long, and starts after its fixed fields.
        # The data of a character is shorter than those.
        shown_size = ActorStreamData.calc_size()
        hidden_size = len(self.payload) - shown_size

        if self.has_secrets:
            payload = '<redacted>'
        elif hidden_size > 0 and self.type in (
            MessageType.STREAM_DATA,
            MessageType.STREAM_DATA_DISCARDABLE,
        ):
            payload = f'{self.payload[:shown_size]!r}<{hidden_size} more>'
        else:
            payload = repr(self.payload)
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
