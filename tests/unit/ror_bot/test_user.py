import pytest

from ror_server_bot.ror_bot.enums import AuthStatus, StreamType
from ror_server_bot.ror_bot.models import (
    CharacterStreamRegister,
    ChatStreamRegister,
    UserInfo,
)
from ror_server_bot.ror_bot.user import User

CHAT_SID = 10
CHARACTER_SID = 11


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
