import pytest

from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    ActorType,
    AuthStatus,
    StreamType,
)
from ror_server_bot.ror_bot.models import (
    ActorStreamRegister,
    AIStreamRegister,
    CharacterStreamRegister,
    ChatStreamRegister,
    StreamRegister,
    UserInfo,
    Vector3,
)
from ror_server_bot.ror_bot.user import (
    MAX_STREAMS_PER_USER,
    StreamNotFoundError,
    TooManyStreamsError,
    User,
)

CHAT_SID = 10
CHARACTER_SID = 11
ACTOR_SID = 12
AI_SID = 13


def make_actor(name: str) -> ActorStreamRegister:
    return ActorStreamRegister(
        type=StreamType.ACTOR,
        status=ActorStreamStatus.UNKNOWN,
        origin_source_id=1,
        origin_stream_id=ACTOR_SID,
        name=name,
        buffer_size=0,
        timestamp=0,
        skin='',
        section_config='',
    )


def get_distances(user: User) -> dict[str, float]:
    """Get the distances that aren't zero"""
    return {
        name: value for name, value in user.stats
        if name.startswith('meters_') and value
    }


@pytest.fixture
def user() -> User:
    """A user with a chat stream and a character stream"""
    user = User(info=UserInfo(
        auth_status=AuthStatus.NONE,
        username='tester',
        user_token='',
        server_password='',
        language='en-US',
        client_name='',
        client_version='',
        client_guid='',
        session_type='',
        session_options='',
    ))
    user.add_stream(ChatStreamRegister(
        type=StreamType.CHAT,
        status=0,
        origin_source_id=1,
        origin_stream_id=CHAT_SID,
        name='chat',
        reg_data='',
    ))
    user.add_stream(CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=0,
        origin_source_id=1,
        origin_stream_id=CHARACTER_SID,
        name='default',
        reg_data='',
    ))
    return user


def test_position_and_rotation_of_unknown_stream(user: User) -> None:
    with pytest.raises(StreamNotFoundError):
        user.get_position(ACTOR_SID)
    with pytest.raises(StreamNotFoundError):
        user.get_rotation(ACTOR_SID)


def test_set_rotation(user: User) -> None:
    assert user.get_rotation(CHARACTER_SID) is None
    user.set_rotation(CHARACTER_SID, 1.5)
    assert user.get_rotation(CHARACTER_SID) == 1.5


def test_vehicle_has_no_rotation(user: User) -> None:
    user.add_stream(make_actor('a.truck'))
    user.set_rotation(ACTOR_SID, 1.5)
    assert user.get_rotation(ACTOR_SID) is None


@pytest.mark.parametrize('sid', [CHAT_SID, AI_SID])
def test_stream_without_a_place(user: User, sid: int) -> None:
    user.add_stream(AIStreamRegister(
        type=StreamType.AI,
        status=0,
        origin_source_id=1,
        origin_stream_id=AI_SID,
        name='traffic',
        reg_data='',
    ))
    user.set_position(sid, Vector3(x=3, y=4))
    user.set_rotation(sid, 1.5)
    assert user.get_position(sid) is None
    assert user.get_rotation(sid) is None
    assert get_distances(user) == {}


@pytest.mark.parametrize('first', [Vector3(), Vector3(x=500, y=20)])
@pytest.mark.parametrize(('register', 'stat'), [
    (None, 'meters_walked'),
    (make_actor('a.truck'), 'meters_driven'),
    (make_actor('a.boat'), 'meters_sailed'),
    (make_actor('a.airplane'), 'meters_flown'),
])
def test_distance_counts_from_the_first_position(
    user: User,
    register: StreamRegister | None,
    stat: str,
    first: Vector3
) -> None:
    sid = CHARACTER_SID
    if register is not None:
        sid = user.add_stream(register).register.origin_stream_id

    assert user.get_position(sid) is None

    user.set_position(sid, first)
    assert user.get_position(sid) == first
    assert get_distances(user) == {}

    second = Vector3(x=first.x + 3, y=first.y + 4)
    user.set_position(sid, second)
    assert user.get_position(sid) == second
    assert get_distances(user) == {stat: 5.0}


@pytest.mark.parametrize(('name', 'actor_type'), [
    ('foo.zip:bar.airplane', ActorType.AIRPLANE),
    ('thing.machine', None),
])
def test_add_stream_sets_actor_type(
    user: User,
    name: str,
    actor_type: ActorType | None
) -> None:
    register = make_actor(name)
    stream = user.add_stream(register)
    assert user.get_stream(ACTOR_SID) is stream
    assert stream.register is register
    assert stream.actor_type is actor_type


def test_add_stream_limits_the_streams(user: User) -> None:
    register = make_actor('a.truck')
    for sid in range(100, 100 + MAX_STREAMS_PER_USER - user.total_streams):
        user.add_stream(register.model_copy(update={'origin_stream_id': sid}))
    stream_ids = user.stream_ids

    with pytest.raises(TooManyStreamsError):
        user.add_stream(register)
    assert user.stream_ids == stream_ids

    # A registration that the server repeats replaces the stream.
    repeated = register.model_copy(update={'origin_stream_id': 100})
    assert user.add_stream(repeated).register is repeated
    assert user.stream_ids == stream_ids

    user.delete_stream(100)
    user.add_stream(register)
    assert user.total_streams == MAX_STREAMS_PER_USER


def test_deleting_the_current_stream_forgets_it(user: User) -> None:
    user.add_stream(make_actor('a.truck'))
    user.set_current_stream(user.unique_id, ACTOR_SID)
    user.delete_stream(CHAT_SID)
    assert user.current_stream is not None

    user.delete_stream(ACTOR_SID)
    assert user.current_stream is None


def test_deleting_a_stream_keeps_another_users_vehicle(user: User) -> None:
    user.add_stream(make_actor('a.truck'))
    user.set_current_stream(user.unique_id + 1, ACTOR_SID)

    # The driver's vehicle has the same stream id.
    user.delete_stream(ACTOR_SID)
    assert user.current_stream is not None


def test_delete_unknown_stream(user: User) -> None:
    with pytest.raises(StreamNotFoundError):
        user.delete_stream(ACTOR_SID)
    assert user.stream_ids == [CHAT_SID, CHARACTER_SID]
