import logging
import time
from datetime import datetime

import pytest

from ror_server_bot.ror_bot.enums import AuthStatus, StreamType
from ror_server_bot.ror_bot.models import (
    CharacterStreamRegister,
    GlobalStats,
    UserInfo,
)
from ror_server_bot.ror_bot.ror_connection import SERVER_UID
from ror_server_bot.ror_bot.user import Stream, StreamNotFoundError
from ror_server_bot.ror_bot.user_registry import (
    UserAlreadyExistsError,
    UserNotFoundError,
    UserRegistry,
)


def make_info(uid: int, username: str = 'player') -> UserInfo:
    return UserInfo(
        unique_id=uid,
        auth_status=AuthStatus.NONE,
        username=username,
        user_token='',
        server_password='',
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    )


def add_stream(users: UserRegistry, uid: int, sid: int) -> Stream:
    return users[uid].add_stream(CharacterStreamRegister(
        type=StreamType.CHARACTER,
        status=0,
        origin_source_id=uid,
        origin_stream_id=sid,
        name='default',
        reg_data='',
    ))


def set_distances(users: UserRegistry, uid: int, scale: int) -> None:
    """Set a different distance for each way to travel"""
    stats = users[uid].stats
    stats.meters_driven = 1 * scale
    stats.meters_sailed = 2 * scale
    stats.meters_walked = 3 * scale
    stats.meters_flown = 4 * scale


def get_distances(stats: GlobalStats) -> tuple[float, float, float, float]:
    return (
        stats.meters_driven,
        stats.meters_sailed,
        stats.meters_walked,
        stats.meters_flown,
    )


def wait_for_clock() -> datetime:
    """Wait until the clock shows a later time, and return that time"""
    start = datetime.now()
    while (now := datetime.now()) <= start:
        time.sleep(0.001)
    return now


@pytest.fixture
def users() -> UserRegistry:
    """A registry with two users"""
    users = UserRegistry()
    users.add(make_info(1, 'first'))
    users.add(make_info(2, 'second'))
    return users


def test_mapping_access(users: UserRegistry) -> None:
    assert list(users) == [1, 2]
    assert len(users) == 2
    assert users[2].username == 'second'
    assert users.get(2) is users[2]
    assert [user.username for user in users.values()] == ['first', 'second']


@pytest.mark.parametrize('owner', [1, 2])
def test_current_stream(users: UserRegistry, owner: int) -> None:
    # Both users have a stream with the same id.
    streams = {uid: add_stream(users, uid, 12) for uid in (1, 2)}
    users[1].set_current_stream(owner, 12)
    assert users.get_current_stream(users[1]) is streams[owner]


@pytest.mark.parametrize('current', [
    pytest.param(None, id='unknown'),
    pytest.param((1, 13), id='no such stream'),
    pytest.param((3, 12), id='no such owner'),
])
def test_missing_current_stream(
    users: UserRegistry,
    current: tuple[int, int] | None
) -> None:
    add_stream(users, 1, 12)
    if current is not None:
        users[1].set_current_stream(*current)
    with pytest.raises(StreamNotFoundError):
        users.get_current_stream(users[1])


@pytest.mark.parametrize('uid', [SERVER_UID, 3])
def test_unknown_uid(users: UserRegistry, uid: int) -> None:
    assert uid not in users
    assert users.get(uid) is None
    with pytest.raises(UserNotFoundError, match=f'uid={uid} not found'):
        users[uid]
    with pytest.raises(UserNotFoundError, match=f'uid={uid} not found'):
        users.delete(uid)
    assert users.stats.connection_times == []


def test_unknown_uid_logs_only_the_known_uids(
    users: UserRegistry,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, 'ror_server_bot')

    assert users.get(3) is None

    (message,) = caplog.messages
    assert str(list(users)) in message
    assert 'username' not in message


def test_add_keeps_user_with_same_uid(users: UserRegistry) -> None:
    user = users[1]

    with pytest.raises(UserAlreadyExistsError, match='uid=1 already exists'):
        users.add(make_info(1, 'other'))

    assert users[1] is user
    assert user.username == 'first'
    assert users.stats.usernames == {'first', 'second'}
    assert users.stats.user_count == 2


def test_update_replaces_only_the_info(users: UserRegistry) -> None:
    user = users[1]
    set_distances(users, 1, 1)
    online_since = user.stats.online_since
    wait_for_clock()

    users.update(make_info(1, 'renamed'))

    assert users[1] is user
    assert user.username == 'renamed'
    assert user.stats.meters_walked == 3
    assert user.stats.online_since == online_since
    assert users.stats.user_count == 2


def test_update_adds_new_user(users: UserRegistry) -> None:
    users.update(make_info(3, 'third'))

    assert users[3].username == 'third'
    assert users.stats.user_count == 3


def test_delete_adds_statistics_to_the_total(users: UserRegistry) -> None:
    set_distances(users, 1, 1)
    set_distances(users, 2, 10)

    users.delete(1)
    assert list(users) == [2]
    assert get_distances(users.stats) == (1, 2, 3, 4)
    assert len(users.stats.connection_times) == 1

    users.delete(2)
    assert list(users) == []
    assert get_distances(users.stats) == (11, 22, 33, 44)
    assert len(users.stats.connection_times) == 2
    assert users.stats.user_count == 2


def test_connection_time_starts_when_the_user_joins() -> None:
    users = UserRegistry()
    before_first = wait_for_clock()
    users.add(make_info(1, 'first'))
    after_first = wait_for_clock()
    users.add(make_info(2, 'second'))
    after_second = datetime.now()

    first = users[1].stats.online_since
    second = users[2].stats.online_since
    assert before_first <= first < after_first <= second <= after_second

    before_leave = wait_for_clock()
    users.delete(1)
    after_leave = datetime.now()

    [connection_time] = users.stats.connection_times
    assert before_leave - first <= connection_time <= after_leave - first


def test_rejoined_user_starts_fresh(users: UserRegistry) -> None:
    user = users[1]
    set_distances(users, 1, 1)
    users.delete(1)
    rejoined_after = wait_for_clock()

    users.add(make_info(1, 'first'))

    assert users[1] is not user
    assert users[1].stats.meters_walked == 0
    assert users[1].stats.online_since >= rejoined_after
    assert users.stats.meters_walked == 3
    assert users.stats.usernames == {'first', 'second'}
    assert users.stats.user_count == 3


def test_by_username(users: UserRegistry) -> None:
    users.add(make_info(3, 'second'))

    assert users.by_username('second') is users[2]
    users.delete(2)
    assert users.by_username('second') is users[3]
    assert users.by_username('nobody') is None


def test_clear_adds_statistics_to_the_total(users: UserRegistry) -> None:
    set_distances(users, 1, 1)
    set_distances(users, 2, 10)
    users.delete(1)
    online_since = users[2].stats.online_since
    before_clear = wait_for_clock()

    users.clear()
    users.clear()

    assert len(users) == 0
    assert get_distances(users.stats) == (11, 22, 33, 44)
    assert len(users.stats.connection_times) == 2
    assert users.stats.connection_times[1] >= before_clear - online_since
    assert users.stats.usernames == {'first', 'second'}
    assert users.stats.user_count == 2


@pytest.mark.parametrize('heard_of', [0, 1, 2])
def test_player_who_stayed_is_counted_once(
    users: UserRegistry,
    heard_of: int
) -> None:
    players = [make_info(1, 'first'), make_info(2, 'second')]
    users.clear()
    # The bot can lose the next connection before it hears of every player.
    users.add(make_info(8, 'bot'), is_bot=True)
    for player in players[:heard_of]:
        users.update(player)
    users.clear()

    users.add(make_info(9, 'bot'), is_bot=True)
    for player in players:
        users.update(player)
    assert users.stats.user_count == 2

    # This is a new visit.
    users.delete(1)
    users.add(make_info(1, 'first'))
    assert users.stats.user_count == 3


@pytest.mark.parametrize('bot_uid', [1, 3])
def test_everyone_is_new_after_a_server_restart(bot_uid: int) -> None:
    users = UserRegistry()
    users.add(make_info(3, 'bot'), is_bot=True)
    users.add(make_info(2, 'player'))
    users.clear()

    # The server starts at the lowest uid again.
    users.add(make_info(bot_uid, 'bot'), is_bot=True)
    users.add(make_info(2, 'player'))
    assert users.stats.user_count == 2


def test_player_can_get_the_uid_of_the_bot_after_a_server_restart() -> None:
    users = UserRegistry()
    users.add(make_info(3, 'bot'), is_bot=True)
    users.clear()

    users.add(make_info(1, 'bot'), is_bot=True)
    users.add(make_info(3, 'bot'))
    users.clear()
    assert users.stats.user_count == 1
    assert len(users.stats.connection_times) == 1


@pytest.mark.parametrize(('uid', 'username'), [
    pytest.param(3, 'first', id='rejoined'),
    pytest.param(1, 'third', id='someone else'),
])
def test_new_player_after_clear_is_counted(
    users: UserRegistry,
    uid: int,
    username: str
) -> None:
    users.clear()
    users.add(make_info(uid, username))
    assert users.stats.user_count == 3


# A script on the server can rename the bot.
@pytest.mark.parametrize('name', ['bot', '[BOT] bot'])
def test_bot_is_not_counted(name: str) -> None:
    users = UserRegistry()
    users.add(make_info(1, 'bot'), is_bot=True)
    set_distances(users, 1, 1)
    # The server sends the bot its own info later.
    users.update(make_info(1, name))
    users.clear()

    # The server can still list the bot of the lost connection.
    users.add(make_info(2, 'bot'), is_bot=True)
    users.add(make_info(1, name))
    users.delete(1)
    users.clear()

    assert get_distances(users.stats) == (0, 0, 0, 0)
    assert users.stats.connection_times == []
    assert users.stats.usernames == set()
    assert users.stats.user_count == 0
