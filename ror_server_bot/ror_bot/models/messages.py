import logging
import re
import struct
from collections.abc import Iterable
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, GetCoreSchemaHandler
from pydantic_core import core_schema

from ror_server_bot import RORNET_VERSION
from ror_server_bot.logging import pformat
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    ActorType,
    AuthStatus,
    CharacterAnimation,
    CharacterCommand,
    Color,
    LightMask,
    NetMask,
    PlayerColor,
    StreamType,
)

from .vector import Vector3

logger = logging.getLogger(__name__)


class WireType:
    """Marks a field as part of its message's wire format."""

    def __init__(self, struct_format: str) -> None:
        """Creates a wire type.

        :param struct_format: The struct format of the field, without a byte
        order.
        """
        self.struct_format = struct_format


class CString(WireType):
    """A text field with a fixed size, padded with null characters.

    The text ends at the first null character. That is applied before the
    bytes are decoded, because the bytes after it can be anything. Invalid
    UTF-8 is replaced, because the server can cut a long name in the middle
    of a character.
    """

    def __init__(self, size: int) -> None:
        """Creates a text field.

        :param size: The size of the field in bytes. A `str` can't have more
        characters than that.
        """
        super().__init__(f'{size}s')
        self.__size = size

    def __get_pydantic_core_schema__(
        self,
        source: Any,
        handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_before_validator_function(
            self.__end_at_null,
            core_schema.str_schema(max_length=self.__size)
            if source is str else handler(source)
        )

    @staticmethod
    def __end_at_null(v: Any) -> Any:
        if isinstance(v, bytes):
            return v.split(b'\x00', 1)[0].decode(errors='replace')
        if isinstance(v, str):
            return v.split('\x00', 1)[0]
        return v


INT32 = WireType('i')
UINT32 = WireType('I')
FLOAT32 = WireType('f')
BOOL = WireType('?')
VECTOR3 = WireType('3f')

Int32 = Annotated[int, INT32]
UInt32 = Annotated[int, UINT32]
Float32 = Annotated[float, FLOAT32]


def pack_text_struct(struct_format: str, *values: Any) -> bytes:
    """Packs the values into bytes, with strings as UTF-8.

    `struct.pack` cuts by bytes, so a string that is too long for its
    field is first cut after the last whole character that fits.

    :param struct_format: The struct format. Every `s` field in it must
    have a string value.
    :param values: The values to pack.
    :return: The values packed into bytes.
    """
    sizes = (int(size) for size in re.findall(r'(\d+)s', struct_format))
    return struct.pack(struct_format, *(
        value.encode()[:next(sizes)].decode(errors='ignore').encode()
        if isinstance(value, str) else value
        for value in values
    ))


class Message(BaseModel):
    """A struct on the wire.

    The fields that have a `WireType` are the members of the struct, in
    order. Other fields aren't on the wire.
    """

    STRUCT_FORMAT: ClassVar[str]
    """The struct format of the object, derived from its fields."""

    WIRE_FIELDS: ClassVar[tuple[str, ...]] = ()
    """The names of the fields that are on the wire."""

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        formats = {
            name: wire_type.struct_format
            for name, field in cls.model_fields.items()
            for wire_type in field.metadata
            if isinstance(wire_type, WireType)
        }
        # A subclass can also declare the format itself, as `BasePacket` does.
        if formats:
            cls.STRUCT_FORMAT = '<' + ''.join(formats.values())
            cls.WIRE_FIELDS = tuple(formats)

    @classmethod
    def calc_size(cls) -> int:
        """The expected size of the `cls.STRUCT_FORMAT` in bytes."""
        return struct.calcsize(cls.STRUCT_FORMAT)

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """Creates an object from the bytes.

        :param data: The bytes to create the object from.
        :return: The object created from the bytes.
        """
        return cls.model_validate(
            dict(zip(
                cls.WIRE_FIELDS,
                struct.unpack(cls.STRUCT_FORMAT, data),
                strict=True
            ))
        )

    def __str__(self) -> str:
        return pformat(self)

    def __bytes__(self) -> bytes:
        return self.pack()

    def pack(self) -> bytes:
        """Packs the object into bytes.

        :return: The object packed into bytes.
        """
        return pack_text_struct(
            self.STRUCT_FORMAT,
            *(getattr(self, name) for name in self.WIRE_FIELDS),
        )


class ServerInfo(Message):
    protocol_version: Annotated[str, CString(20)] = RORNET_VERSION
    """The protocol version of the server."""
    terrain_name: Annotated[str, CString(128)] = ''
    """The name of the terrain."""
    server_name: Annotated[str, CString(128)] = ''
    """The name of the server."""
    has_password: Annotated[bool, BOOL] = False
    """Whether the server has a password."""
    motd: Annotated[str, CString(4096)] = ''
    """Message of the Day (.motd file contents)."""


class UserInfo(Message):
    # A validation error would otherwise show the token or the password.
    model_config = ConfigDict(hide_input_in_errors=True)

    unique_id: UInt32 = Field(default=0, ge=0)
    """The unique id of the user (set by the server)."""
    auth_status: Annotated[AuthStatus, INT32]
    """The authentication status of the user (set by the server)."""
    slot_num: Int32 = -1
    """The slot number the user occupies in the server (set by the
    server)."""
    color_num: Int32 = -1
    """The color number of the user (set by the server)."""
    username: Annotated[str, CString(40)]
    user_token: Annotated[str, CString(40)]
    server_password: Annotated[str, CString(40)]
    language: Annotated[str, CString(10)]
    """The language of the user (e.g. "de-DE" or "en-US")."""
    client_name: Annotated[str, CString(10)]
    """The name and version of the client."""
    client_version: Annotated[str, CString(25)]
    """The version of the client (e.g. "2022.12")."""
    client_guid: Annotated[str, CString(40)]
    session_type: Annotated[str, CString(10)]
    """The requested session type (e.g. "normal" "bot" "rcon")"""
    session_options: Annotated[str, CString(128)]
    """Reserved for future options."""

    def __repr_args__(self) -> Iterable[tuple[str | None, Any]]:
        """Redact the secrets in every string form, including `pformat`
        and the models that hold a user info. An empty value is shown."""
        for name, value in super().__repr_args__():
            if name in ('user_token', 'server_password') and value:
                yield name, '<redacted>'
            else:
                yield name, value

    @property
    def user_color(self) -> str:
        """Get the hex color of the username."""
        colors = list(PlayerColor)
        if -1 < self.color_num < len(colors):
            return colors[self.color_num].value
        return Color.WHITE.value


class BaseStreamRegister(Message):
    type: Annotated[StreamType, INT32]
    status: Int32
    origin_source_id: Int32
    origin_stream_id: Int32
    name: Annotated[str, CString(128)]
    """The name of the stream."""


class GenericStreamRegister(BaseStreamRegister):
    type: Annotated[
        Literal[StreamType.CHAT, StreamType.CHARACTER, StreamType.AI],
        INT32
    ]
    reg_data: Annotated[str, CString(128)]


class ChatStreamRegister(GenericStreamRegister):
    type: Annotated[Literal[StreamType.CHAT], INT32]


class CharacterStreamRegister(GenericStreamRegister):
    type: Annotated[Literal[StreamType.CHARACTER], INT32]

    position: Vector3 = Field(default_factory=Vector3)
    """The position of the character in meters."""
    rotation: float = 0.0
    """The rotation of the character in radians."""


class AIStreamRegister(GenericStreamRegister):
    type: Annotated[Literal[StreamType.AI], INT32]


class ActorStreamRegister(BaseStreamRegister):
    type: Annotated[Literal[StreamType.ACTOR], INT32]
    status: Annotated[ActorStreamStatus, INT32]
    buffer_size: Int32
    timestamp: Int32
    skin: Annotated[str, CString(60)]
    section_config: Annotated[str, CString(60)]

    actor_type: ActorType | None = None
    """The type of the actor (parsed from the actor filename)."""

    position: Vector3 = Field(default_factory=Vector3)
    """The position of the actor in meters."""
    rotation: float = 0.0
    """The rotation of the actor in radians."""


StreamRegister = Annotated[
    ChatStreamRegister
    | CharacterStreamRegister
    | AIStreamRegister
    | ActorStreamRegister,
    Field(discriminator='type')
]


def stream_register_factory(data: bytes) -> StreamRegister:
    """Creates a stream register of the given type.

    :param data: The bytes to create the stream register from.
    :return: The stream register of the given type.
    """
    stream_type = StreamType(struct.unpack('<i', data[:4])[0])
    if stream_type is StreamType.CHAT:
        return ChatStreamRegister.from_bytes(data)
    elif stream_type is StreamType.CHARACTER:
        return CharacterStreamRegister.from_bytes(data)
    elif stream_type is StreamType.AI:
        return AIStreamRegister.from_bytes(data)
    elif stream_type is StreamType.ACTOR:
        return ActorStreamRegister.from_bytes(data)
    raise ValueError(f'Invalid stream type: {stream_type!r}')


class CharacterPositionStreamData(Message):
    command: Annotated[Literal[CharacterCommand.POSITION], INT32]
    position: Annotated[Vector3, VECTOR3]
    rotation: Float32
    """The rotation in radians."""
    animation_time: Float32
    animation_mode: Annotated[CharacterAnimation, CString(10)]

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """Creates a character position from the bytes.

        :param data: The bytes to create the character position from.
        :return: The character position created from the bytes.
        """
        command, x, y, z, *values = struct.unpack(
            cls.STRUCT_FORMAT,
            data
        )
        return cls.model_validate(
            dict(zip(
                cls.model_fields.keys(),
                (command, Vector3(x=x, y=y, z=z), *values),
                strict=True
            ))
        )

    def pack(self) -> bytes:
        """Packs the character position into bytes.

        :return: The character position packed into bytes.
        """
        return struct.pack(
            self.STRUCT_FORMAT,
            self.command,
            *self.position,
            self.rotation,
            self.animation_time,
            self.animation_mode.value.encode(),
        )


class CharacterAttachStreamData(Message):
    command: Annotated[Literal[CharacterCommand.ATTACH], INT32]
    source_id: Int32
    stream_id: Int32
    position: Int32


class CharacterDetachStreamData(Message):
    command: Annotated[Literal[CharacterCommand.DETACH], INT32]


# TODO: Add support for node_data, wheel_data, and animation_key_states
"""
node_data is a list of 3f (x, y, z) values that represent the position
of each node in the vehicle. The data is sent as 3h (short) values and
are compressed by a factor that is unique to each vehicle,
m_net_node_compression. The node_data includes camera nodes.
"""


class ActorStreamData(Message):
    time: Int32
    """Time in milliseconds."""
    engine_speed: Float32
    """The engine speed in RPM."""
    engine_force: Float32
    """The engine acceleration."""
    engine_clutch: Float32
    engine_gear: Int32
    steering: Float32
    brake: Float32
    wheel_speed: Float32
    flag_mask: Annotated[NetMask, UINT32]
    light_mask: Annotated[LightMask, UINT32]
    position: Annotated[Vector3, VECTOR3]
    node_data: bytes
    """The rest of the message, which has no fixed size."""

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """Creates a vehicle state from the bytes.

        :param data: The bytes to create the vehicle state from.
        :return: The vehicle state created from the bytes.
        """
        *values, x, y, z = struct.unpack(
            cls.STRUCT_FORMAT,
            data[:cls.calc_size()]
        )

        node_data = data[cls.calc_size():]

        return cls.model_validate(
            dict(zip(
                cls.model_fields.keys(),
                (*values, Vector3(x=x, y=y, z=z), node_data),
                strict=True
            ))
        )

    def pack(self) -> bytes:
        """Packs the vehicle state into bytes.

        :return: The vehicle state packed into bytes.
        """
        return struct.pack(
            f'{self.STRUCT_FORMAT}{len(self.node_data)}s',
            self.time,
            self.engine_speed,
            self.engine_force,
            self.engine_clutch,
            self.engine_gear,
            self.steering,
            self.brake,
            self.wheel_speed,
            self.flag_mask,
            self.light_mask,
            *self.position,
            self.node_data,
        )


StreamData = (
    CharacterAttachStreamData
    | CharacterPositionStreamData
    | CharacterDetachStreamData
    | ActorStreamData
)


def stream_data_factory(type: StreamType, data: bytes) -> StreamData:
    """Creates a stream data of the given type.

    :param type: The type of the stream data.
    :param data: The bytes to create the stream data from.
    :return: The stream data of the given type.
    """
    stream_data: StreamData | None = None
    if type is StreamType.CHARACTER:
        command = CharacterCommand(struct.unpack('<i', data[:4])[0])
        if command is CharacterCommand.ATTACH:
            stream_data = CharacterAttachStreamData.from_bytes(data)
        elif command is CharacterCommand.POSITION:
            stream_data = CharacterPositionStreamData.from_bytes(data)
        elif command is CharacterCommand.DETACH:
            stream_data = CharacterDetachStreamData.from_bytes(data)
        else:
            raise ValueError(f'Invalid character command: {command!r}')
    elif type is StreamType.ACTOR:
        stream_data = ActorStreamData.from_bytes(data)
    else:
        raise ValueError(f'Invalid stream type: {type!r}')
    return stream_data
