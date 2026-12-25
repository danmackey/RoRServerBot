from pathlib import Path

import pytest

from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    ActorType,
    AuthStatus,
    StreamType,
)
from ror_server_bot.ror_bot.models import (
    ActorStreamRegister,
    CharacterStreamRegister,
    ChatStreamRegister,
    UserInfo,
)
from ror_server_bot.ror_bot.user import StreamNotFoundError, User

CHAT_SID = 10
CHARACTER_SID = 11
ACTOR_SID = 12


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


def test_set_rotation(user: User) -> None:
    user.set_rotation(CHARACTER_SID, 1.5)
    assert user.get_rotation(CHARACTER_SID) == 1.5


def test_set_rotation_ignores_chat_stream(user: User) -> None:
    user.set_rotation(CHAT_SID, 1.5)
    assert user.get_rotation(CHAT_SID) is None


@pytest.mark.parametrize(('name', 'actor_type'), [
    ('foo.zip:bar.airplane', ActorType.AIRPLANE),
    ('thing.machine', None),
])
def test_add_stream_sets_actor_type(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    user: User,
    name: str,
    actor_type: ActorType | None
) -> None:
    truck_list = tmp_path / 'truck_to_name.json'
    truck_list.write_text('{}')
    monkeypatch.setattr(
        'ror_server_bot.ror_bot.user.TRUCK_TO_NAME_FILE',
        truck_list
    )
    stream = ActorStreamRegister(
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
    user.add_stream(stream)
    assert user.get_stream(ACTOR_SID) is stream
    assert stream.actor_type is actor_type


def test_delete_unknown_stream(user: User) -> None:
    with pytest.raises(StreamNotFoundError):
        user.delete_stream(ACTOR_SID)
    assert user.stream_ids == [CHAT_SID, CHARACTER_SID]
