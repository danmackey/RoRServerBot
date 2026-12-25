"""Wire format of the message models

The golden bytes follow the C structs in the RoRnet headers, which have no
padding. See `docs/protocol.md` for which header applies to what. The
character structs are in `source/main/network/Network.h` of `rigs-of-rods`.
Don't build golden bytes from a model's `STRUCT_FORMAT`, or they can't catch a
mistake in it.
"""

import struct
from collections.abc import Callable
from enum import IntFlag

import pytest
from pydantic import BaseModel, ValidationError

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
from ror_server_bot.ror_bot.models import (
    ActorStreamData,
    ActorStreamRegister,
    AIStreamRegister,
    CharacterAttachStreamData,
    CharacterPositionStreamData,
    CharacterStreamRegister,
    ChatStreamRegister,
    Message,
    ServerInfo,
    stream_data_factory,
    stream_register_factory,
    StreamData,
    StreamRegister,
    UserInfo,
    Vector3,
)
from ror_server_bot.ror_bot.models.messages import (
    BaseStreamRegister,
    CharacterDetachStreamData,
    GenericStreamRegister,
)
from ror_server_bot.ror_bot.models.packets import BasePacket
from ror_server_bot.ror_bot.user import User

SERVER_INFO = ServerInfo(
    protocol_version='RoRnet_2.45',
    terrain_name='simple2.terrn2',
    server_name='Test server',
    has_password=True,
    motd='Welcome!',
)
SERVER_INFO_BYTES = struct.pack(
    '<20s128s128sB4096s',
    b'RoRnet_2.45',
    b'simple2.terrn2',
    b'Test server',
    1,
    b'Welcome!',
)

# Every string fills its field, so there is no NUL padding to strip.
FULL_SERVER_INFO = ServerInfo(
    protocol_version='p' * 20,
    terrain_name='t' * 128,
    server_name='s' * 128,
    has_password=False,
    motd='m' * 4096,
)
FULL_SERVER_INFO_BYTES = struct.pack(
    '<20s128s128sB4096s',
    b'p' * 20,
    b't' * 128,
    b's' * 128,
    0,
    b'm' * 4096,
)

USER_INFO = UserInfo(
    unique_id=4_000_000_000,
    auth_status=AuthStatus.ADMIN | AuthStatus.RANKED,
    slot_num=-1,
    color_num=5,
    username='Jürgen',
    user_token='token',  # noqa: S106
    server_password='password',  # noqa: S106
    language='de-DE',
    client_name='ror',
    client_version='2022.12',
    client_guid='guid',
    session_type='normal',
    session_options='options',
)
USER_INFO_BYTES = struct.pack(
    '<Iiii40s40s40s10s10s25s40s10s128s',
    4_000_000_000,
    0b11,
    -1,
    5,
    b'J\xc3\xbcrgen',
    b'token',
    b'password',
    b'de-DE',
    b'ror',
    b'2022.12',
    b'guid',
    b'normal',
    b'options',
)

GENERIC_REGISTER = GenericStreamRegister(
    type=StreamType.CHAT,
    status=1,
    origin_source_id=7,
    origin_stream_id=10,
    name='chat',
    reg_data='data',
)
CHAT_REGISTER = ChatStreamRegister(
    type=StreamType.CHAT,
    status=1,
    origin_source_id=7,
    origin_stream_id=10,
    name='chat',
    reg_data='data',
)
CHAT_REGISTER_BYTES = struct.pack(
    '<4i128s128s', 3, 1, 7, 10, b'chat', b'data'
)

CHARACTER_REGISTER = CharacterStreamRegister(
    type=StreamType.CHARACTER,
    status=0,
    origin_source_id=-1,
    origin_stream_id=11,
    name='default',
    reg_data='\x02',
)
CHARACTER_REGISTER_BYTES = struct.pack(
    '<4i128s128s', 1, 0, -1, 11, b'default', b'\x02'
)

ACTOR_REGISTER = ActorStreamRegister(
    type=StreamType.ACTOR,
    status=ActorStreamStatus.MISMATCH,
    origin_source_id=7,
    origin_stream_id=12,
    name='semi.truck',
    buffer_size=1234,
    timestamp=-5678,
    skin='red',
    section_config='long',
)
ACTOR_REGISTER_BYTES = struct.pack(
    '<4i128s2i60s60s',
    0,
    -2,
    7,
    12,
    b'semi.truck',
    1234,
    -5678,
    b'red',
    b'long',
)

# The floats are exact in 32 bits, so they survive a round trip.
CHARACTER_POSITION = CharacterPositionStreamData(
    command=CharacterCommand.POSITION,
    position=Vector3(x=1.5, y=-2.25, z=512.125),
    rotation=0.75,
    animation_time=-0.5,
    animation_mode=CharacterAnimation.SIDE_STEP,
)
CHARACTER_POSITION_BYTES = struct.pack(
    '<i5f10s', 1, 1.5, -2.25, 512.125, 0.75, -0.5, b'Side_step'
)

CHARACTER_ATTACH = CharacterAttachStreamData(
    command=CharacterCommand.ATTACH,
    source_id=7,
    stream_id=12,
    position=-1,
)
CHARACTER_ATTACH_BYTES = struct.pack('<4i', 2, 7, 12, -1)

CHARACTER_DETACH = CharacterDetachStreamData(command=CharacterCommand.DETACH)
CHARACTER_DETACH_BYTES = struct.pack('<i', 3)

ACTOR_DATA = ActorStreamData(
    time=-1000,
    engine_speed=850.5,
    engine_force=0.25,
    engine_clutch=0.5,
    engine_gear=-1,
    steering=-0.75,
    brake=1.0,
    wheel_speed=12.5,
    flag_mask=NetMask.HORN | NetMask.ENGINE_MODE_MANUAL_RANGES,
    light_mask=LightMask.CUSTOM_1 | LightMask.BLINK_WARN,
    position=Vector3(x=1.5, y=-2.25, z=512.125),
    node_data=b'\x00\x01nodes\x00',
)
ACTOR_DATA_BYTES = struct.pack(
    '<i3fi3f2I3f8s',
    -1000,
    850.5,
    0.25,
    0.5,
    -1,
    -0.75,
    1.0,
    12.5,
    1 << 0 | 1 << 12,
    1 << 0 | 1 << 19,
    1.5,
    -2.25,
    512.125,
    b'\x00\x01nodes\x00',
)


@pytest.mark.parametrize(
    ('message', 'data'),
    [
        pytest.param(
            SERVER_INFO,
            SERVER_INFO_BYTES,
            id='server-info',
        ),
        pytest.param(
            FULL_SERVER_INFO,
            FULL_SERVER_INFO_BYTES,
            id='server-info-full',
        ),
        pytest.param(USER_INFO, USER_INFO_BYTES, id='user-info'),
        pytest.param(
            GENERIC_REGISTER,
            CHAT_REGISTER_BYTES,
            id='generic-register',
        ),
        pytest.param(CHAT_REGISTER, CHAT_REGISTER_BYTES, id='chat-register'),
        pytest.param(
            CHARACTER_REGISTER,
            CHARACTER_REGISTER_BYTES,
            id='character-register',
        ),
        pytest.param(
            ACTOR_REGISTER,
            ACTOR_REGISTER_BYTES,
            id='actor-register',
        ),
        pytest.param(
            CHARACTER_POSITION,
            CHARACTER_POSITION_BYTES,
            id='character-position',
        ),
        pytest.param(
            CHARACTER_ATTACH,
            CHARACTER_ATTACH_BYTES,
            id='character-attach',
        ),
        pytest.param(
            CHARACTER_DETACH,
            CHARACTER_DETACH_BYTES,
            id='character-detach',
        ),
        pytest.param(ACTOR_DATA, ACTOR_DATA_BYTES, id='actor-data'),
    ],
)
def test_round_trip(message: Message, data: bytes) -> None:
    packed = message.pack()
    assert packed == data
    assert type(message).from_bytes(packed) == message


@pytest.mark.parametrize(
    ('flags', 'names'),
    [
        pytest.param(
            AuthStatus,
            ['ADMIN', 'RANKED', 'MOD', 'BOT', 'BANNED'],
            id='auth-status',
        ),
        pytest.param(
            NetMask,
            [
                'HORN',
                'POLICE_AUDIO',
                'PARTICLE',
                'PARKING_BRAKE',
                'TRACTION_CONTROL_ACTIVE',
                'ANTI_LOCK_BRAKES_ACTIVE',
                'ENGINE_CONTACT',
                'ENGINE_RUN',
                'ENGINE_MODE_AUTOMATIC',
                'ENGINE_MODE_SEMIAUTO',
                'ENGINE_MODE_MANUAL',
                'ENGINE_MODE_MANUAL_STICK',
                'ENGINE_MODE_MANUAL_RANGES',
            ],
            id='net-mask',
        ),
        pytest.param(
            LightMask,
            [
                *(f'CUSTOM_{i}' for i in range(1, 11)),
                'HEADLIGHT',
                'HIGH_BEAMS',
                'FOG_LIGHTS',
                'SIDE_LIGHTS',
                'BRAKES',
                'REVERSE',
                'BEACONS',
                'BLINK_LEFT',
                'BLINK_RIGHT',
                'BLINK_WARN',
            ],
            id='light-mask',
        ),
    ],
)
def test_flag_bits(flags: type[IntFlag], names: list[str]) -> None:
    """The names are in the order of the header's bits, from bit 0"""
    assert {flag.name: flag.value for flag in flags} == {
        name: 1 << bit for bit, name in enumerate(names)
    }


def test_character_animation_names() -> None:
    """The names are the ones that the game's `Character.cpp` sends"""
    assert {animation.value for animation in CharacterAnimation} == {
        'Idle_sway',
        'Spot_swim',
        'Walk',
        'Run',
        'Swim_loop',
        'Turn',
        'Driving',
        'Side_step',
    }


def test_actor_stream_status_values() -> None:
    assert {status.name: status.value for status in ActorStreamStatus} == {
        'MISMATCH': -2,
        'INVALID': -1,
        'UNKNOWN': 0,
        'SUCCESS': 1,
    }


SIZES: dict[type[Message], int] = {
    BasePacket: 16,
    ServerInfo: 4373,
    UserInfo: 359,
    BaseStreamRegister: 144,
    GenericStreamRegister: 272,
    ActorStreamRegister: 272,
    CharacterPositionStreamData: 34,
    CharacterAttachStreamData: 16,
    CharacterDetachStreamData: 4,
    ActorStreamData: 52,
}
"""The `sizeof` of each C struct. Two formats don't match a struct:

- `BaseStreamRegister` is the part that both stream registers share, which is
  `RoRnet::StreamRegister` without `data`.
- `ActorStreamData` is `RoRnet::VehicleState` (40 bytes) and the position of
  the first node (12 bytes).
"""


@pytest.mark.parametrize(
    ('model', 'size'),
    [pytest.param(model, size, id=model.__name__)
     for model, size in SIZES.items()],
)
def test_struct_size(
    model: type[Message],
    size: int,
) -> None:
    assert struct.calcsize(model.STRUCT_FORMAT) == size
    assert model.STRUCT_FORMAT.startswith('<')


@pytest.mark.parametrize(
    ('model', 'expected'),
    [
        (ServerInfo, '<20s128s128s?4096s'),
        (UserInfo, '<Iiii40s40s40s10s10s25s40s10s128s'),
        (BaseStreamRegister, '<iiii128s'),
        (GenericStreamRegister, '<iiii128s128s'),
        (ChatStreamRegister, '<iiii128s128s'),
        (CharacterStreamRegister, '<iiii128s128s'),
        (AIStreamRegister, '<iiii128s128s'),
        (ActorStreamRegister, '<iiii128sii60s60s'),
        (CharacterPositionStreamData, '<i3fff10s'),
        (CharacterAttachStreamData, '<iiii'),
        (CharacterDetachStreamData, '<i'),
        (ActorStreamData, '<ifffifffII3f'),
    ],
)
def test_derived_struct_format(
    model: type[Message],
    expected: str,
) -> None:
    assert expected == model.STRUCT_FORMAT


def test_every_struct_format_has_a_size() -> None:
    def get_formats(model: type[BaseModel]) -> set[str]:
        own = vars(model).get('STRUCT_FORMAT')
        formats: set[str] = set() if own is None else {own}
        return formats.union(*map(get_formats, model.__subclasses__()))

    assert get_formats(Message) == {model.STRUCT_FORMAT for model in SIZES}


@pytest.mark.parametrize(
    ('message', 'data', 'text'),
    [
        pytest.param(SERVER_INFO, SERVER_INFO_BYTES, b'Welcome!', id='motd'),
        pytest.param(
            CHAT_REGISTER,
            CHAT_REGISTER_BYTES,
            b'chat',
            id='stream-name',
        ),
        pytest.param(
            CHARACTER_POSITION,
            CHARACTER_POSITION_BYTES,
            b'Side_step',
            id='animation-mode',
        ),
    ],
)
def test_text_ends_at_first_nul(
    message: Message,
    data: bytes,
    text: bytes,
) -> None:
    """The bytes after the NUL can be anything, even invalid UTF-8"""
    start = data.index(text) + len(text) + 1
    garbage = b'\xffjunk'[:len(data) - start]
    dirty = data[:start] + garbage + data[start + len(garbage):]

    assert len(dirty) == len(data)
    assert type(message).from_bytes(dirty) == message


def test_cut_username_is_readable() -> None:
    """The server cuts long names, which can split a character"""
    values = list(USER_INFO.model_dump().values())
    data = struct.pack(
        UserInfo.STRUCT_FORMAT,
        *(v.encode() if isinstance(v, str) else v for v in values[:4]),
        '\u0436'.encode() * 19 + b'\xef',
        *(v.encode() if isinstance(v, str) else v for v in values[5:]),
    )
    assert UserInfo.from_bytes(data).username == '\u0436' * 19 + '\ufffd'


@pytest.mark.parametrize(
    ('message', 'field', 'offset', 'size'),
    [
        pytest.param(SERVER_INFO, 'terrain_name', 20, 128, id='terrain-name'),
        pytest.param(SERVER_INFO, 'motd', 277, 4096, id='motd'),
        pytest.param(USER_INFO, 'username', 16, 40, id='username'),
        pytest.param(
            USER_INFO,
            'session_options',
            231,
            128,
            id='session-options',
        ),
        pytest.param(CHAT_REGISTER, 'name', 16, 128, id='stream-name'),
        pytest.param(CHAT_REGISTER, 'reg_data', 144, 128, id='reg-data'),
        pytest.param(ACTOR_REGISTER, 'name', 16, 128, id='actor-name'),
        pytest.param(ACTOR_REGISTER, 'skin', 152, 60, id='skin'),
        pytest.param(
            ACTOR_REGISTER,
            'section_config',
            212,
            60,
            id='section-config',
        ),
    ],
)
def test_long_text_is_cut_between_characters(
    message: Message,
    field: str,
    offset: int,
    size: int,
) -> None:
    """The text fits the limit in characters, but not in bytes"""
    def set_text(text: str) -> Message:
        return type(message).model_validate(
            message.model_dump() | {field: text}
        )

    text = 'a' + '\u00e9' * (size - 1)
    # The field's last byte would be half a character.
    whole = 'a' + '\u00e9' * (size // 2 - 1)

    packed = set_text(text).pack()
    assert packed[offset:offset + size] == whole.encode() + b'\x00'
    assert type(message).from_bytes(packed) == set_text(whole)

    cut = packed[:offset] + text.encode()[:size] + packed[offset + size:]
    assert type(message).from_bytes(cut) == set_text(whole + '\ufffd')


@pytest.mark.parametrize('character', ['\u00e9', '\u6f22', '\U0001f600'])
def test_cut_drops_every_byte_of_a_character(character: str) -> None:
    """All but the last byte of the character fit in the field"""
    start = 'a' * (41 - len(character.encode()))
    user_info = USER_INFO.model_copy(update={'username': start + character})
    assert user_info.pack()[16:56] == start.encode().ljust(40, b'\x00')


def test_text_that_fills_its_field_is_not_cut() -> None:
    user_info = USER_INFO.model_copy(update={'username': '\u00e9' * 20})
    assert user_info.pack()[16:56] == '\u00e9'.encode() * 20


@pytest.mark.parametrize(
    ('register', 'state', 'data'),
    [
        pytest.param(
            CHARACTER_REGISTER,
            {'position': Vector3(x=1.5), 'rotation': 0.5},
            CHARACTER_REGISTER_BYTES,
            id='character',
        ),
        pytest.param(
            ACTOR_REGISTER,
            {
                'position': Vector3(x=1.5),
                'rotation': 0.5,
                'actor_type': ActorType.TRUCK,
            },
            ACTOR_REGISTER_BYTES,
            id='actor',
        ),
    ],
)
def test_fields_without_wire_type_are_not_packed(
    register: Message,
    state: dict[str, object],
    data: bytes,
) -> None:
    assert register.model_copy(update=state).pack() == data


@pytest.mark.parametrize(
    ('model', 'data'),
    [
        pytest.param(ServerInfo, SERVER_INFO_BYTES, id='server-info'),
        pytest.param(UserInfo, USER_INFO_BYTES, id='user-info'),
        pytest.param(ActorStreamRegister, ACTOR_REGISTER_BYTES, id='actor'),
        pytest.param(
            CharacterAttachStreamData,
            CHARACTER_ATTACH_BYTES,
            id='character-attach',
        ),
    ],
)
def test_wrong_length_is_rejected(model: type[Message], data: bytes) -> None:
    for wrong in data[:-1], data + b'\x00':
        with pytest.raises(struct.error, match='requires a buffer'):
            model.from_bytes(wrong)


@pytest.mark.parametrize(
    ('message', 'limits'),
    [
        pytest.param(
            SERVER_INFO,
            {
                'protocol_version': 20,
                'terrain_name': 128,
                'server_name': 128,
                'motd': 4096,
            },
            id='server-info',
        ),
        pytest.param(
            USER_INFO,
            {
                'username': 40,
                'user_token': 40,
                'server_password': 40,
                'language': 10,
                'client_name': 10,
                'client_version': 25,
                'client_guid': 40,
                'session_type': 10,
                'session_options': 128,
            },
            id='user-info',
        ),
        pytest.param(
            CHAT_REGISTER,
            {'name': 128, 'reg_data': 128},
            id='chat-register',
        ),
        pytest.param(
            ACTOR_REGISTER,
            {'name': 128, 'skin': 60, 'section_config': 60},
            id='actor-register',
        ),
    ],
)
def test_text_is_limited(message: Message, limits: dict[str, int]) -> None:
    data = message.model_dump()
    for field, limit in limits.items():
        # The text after a NUL doesn't count.
        text = 'x' * limit
        valid = type(message).model_validate(data | {field: text + '\0junk'})
        assert getattr(valid, field) == text

        with pytest.raises(ValidationError, match=field):
            type(message).model_validate(data | {field: text + 'x'})


@pytest.mark.parametrize(
    ('data', 'expected'),
    [
        pytest.param(ACTOR_REGISTER_BYTES, ACTOR_REGISTER, id='actor'),
        pytest.param(
            CHARACTER_REGISTER_BYTES,
            CHARACTER_REGISTER,
            id='character',
        ),
        pytest.param(CHAT_REGISTER_BYTES, CHAT_REGISTER, id='chat'),
    ],
)
def test_stream_register_factory(
    data: bytes,
    expected: StreamRegister,
) -> None:
    # Pydantic models are only equal if they have the same type.
    assert stream_register_factory(data) == expected


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(ACTOR_REGISTER_BYTES, id='actor'),
        pytest.param(CHARACTER_REGISTER_BYTES, id='character'),
    ],
)
def test_stream_registers_do_not_share_position(data: bytes) -> None:
    first = stream_register_factory(data)
    second = stream_register_factory(data)
    assert isinstance(first, ActorStreamRegister | CharacterStreamRegister)
    assert isinstance(second, ActorStreamRegister | CharacterStreamRegister)

    assert first.position is not second.position
    first.position[0] = 1.5
    assert second.position == Vector3()


@pytest.mark.parametrize('stream_type', [
    StreamType.CHAT,
    StreamType.CHARACTER,
    StreamType.AI,
])
def test_generic_stream_register_accepts_any_name(
    stream_type: StreamType
) -> None:
    data = struct.pack('<4i128s128s', stream_type, 0, 7, 10, b'other', b'1')
    stream = stream_register_factory(data)
    assert stream.type is stream_type
    assert stream.name == 'other'
    assert stream.pack() == data


def test_stream_register_factory_rejects_unknown_type() -> None:
    data = struct.pack('<4i128s128s', 4, 0, 7, 10, b'default', b'')
    with pytest.raises(ValueError, match='not a valid StreamType'):
        stream_register_factory(data)


@pytest.mark.parametrize(
    ('stream_type', 'data', 'expected'),
    [
        pytest.param(
            StreamType.CHARACTER,
            CHARACTER_POSITION_BYTES,
            CHARACTER_POSITION,
            id='character-position',
        ),
        pytest.param(
            StreamType.CHARACTER,
            CHARACTER_ATTACH_BYTES,
            CHARACTER_ATTACH,
            id='character-attach',
        ),
        pytest.param(
            StreamType.CHARACTER,
            CHARACTER_DETACH_BYTES,
            CHARACTER_DETACH,
            id='character-detach',
        ),
        pytest.param(
            StreamType.ACTOR,
            ACTOR_DATA_BYTES,
            ACTOR_DATA,
            id='actor',
        ),
    ],
)
def test_stream_data_factory(
    stream_type: StreamType,
    data: bytes,
    expected: StreamData,
) -> None:
    assert stream_data_factory(stream_type, data) == expected


@pytest.mark.parametrize(
    ('stream_type', 'command', 'error'),
    [
        pytest.param(
            StreamType.CHARACTER,
            0,
            'Invalid character command',
            id='invalid-command',
        ),
        pytest.param(
            StreamType.CHARACTER,
            4,
            'not a valid CharacterCommand',
            id='unknown-command',
        ),
        pytest.param(StreamType.AI, 1, 'Invalid stream type', id='ai'),
        pytest.param(StreamType.CHAT, 1, 'Invalid stream type', id='chat'),
    ],
)
def test_stream_data_factory_rejects(
    stream_type: StreamType,
    command: int,
    error: str,
) -> None:
    with pytest.raises(ValueError, match=error):
        stream_data_factory(stream_type, struct.pack('<i', command))


@pytest.mark.parametrize(
    ('color_num', 'expected'),
    [
        pytest.param(-1, Color.WHITE, id='unset'),
        pytest.param(0, PlayerColor.GREEN, id='first'),
        pytest.param(24, PlayerColor.DARK_YELLOW, id='last'),
        pytest.param(25, Color.WHITE, id='out-of-range'),
    ],
)
def test_user_color(color_num: int, expected: Color | PlayerColor) -> None:
    user_info = USER_INFO.model_copy(update={'color_num': color_num})
    assert user_info.user_color == expected.value


def test_bytes_and_str() -> None:
    assert bytes(USER_INFO) == USER_INFO_BYTES
    assert "username='Jürgen'" in str(USER_INFO)


@pytest.mark.parametrize('to_text', [str, repr, pformat])
@pytest.mark.parametrize('is_nested', [False, True])
def test_user_info_redacts_secrets(
    to_text: Callable[[object], str],
    is_nested: bool
) -> None:
    user_info = USER_INFO.model_copy(
        update={'user_token': 'SECRET-1', 'server_password': 'SECRET-2'}
    )
    text = to_text(User(info=user_info) if is_nested else user_info)

    assert "user_token='<redacted>'" in text
    assert "server_password='<redacted>'" in text
    assert 'SECRET' not in text


def test_user_info_shows_empty_secrets() -> None:
    user_info = USER_INFO.model_copy(
        update={'user_token': '', 'server_password': ''}
    )
    assert "user_token=''" in str(user_info)
    assert "server_password=''" in str(user_info)


@pytest.mark.parametrize('field', ['user_token', 'server_password'])
def test_user_info_error_hides_input(field: str) -> None:
    values = USER_INFO.model_dump() | {field: 'SECRET' * 7}

    with pytest.raises(ValidationError, match=field) as exc_info:
        UserInfo.model_validate(values)
    assert 'SECRET' not in str(exc_info.value)
    assert 'SECRET' not in repr(exc_info.value)
