"""The typed events, and how mypy checks their listeners

Each `type: ignore` below marks a listener that mypy has to reject. If it
accepts one, the comment is unused and `task check:types` fails.
"""
# mypy: warn-unused-ignores

import asyncio
import dataclasses
import functools
import logging
from collections.abc import Iterator

import pytest

from ror_server_bot.logging import pformat
from ror_server_bot.ror_bot import RoRClientEvent
from ror_server_bot.ror_bot.enums import AuthStatus
from ror_server_bot.ror_bot.events import (
    ChatEvent,
    Event,
    FrameStepEvent,
    StreamDataEvent,
    UserInfoEvent,
    UserJoinEvent,
    UserLeaveEvent,
)
from ror_server_bot.ror_bot.models import StreamData, UserInfo
from ror_server_bot.ror_bot.ror_connection import RoRConnection
from ror_server_bot.ror_bot.user import User

UID = 8


@pytest.fixture
def connection() -> RoRConnection:
    """A connection that has not been opened"""
    return RoRConnection(
        username='bot',
        user_token='',
        password='',
        host='127.0.0.1',
        port=12000,
    )


def test_wrong_listeners_fail_type_check(connection: RoRConnection) -> None:
    def on_join(event: UserJoinEvent) -> None: ...

    async def on_join_async(event: UserJoinEvent) -> None: ...

    def on_two_arguments(uid: int, message: str) -> None: ...

    def on_present_data(data: StreamData) -> None: ...

    connection.on(ChatEvent, on_join)  # type: ignore[arg-type]
    connection.on(ChatEvent, on_join_async)  # type: ignore[arg-type]
    connection.on(ChatEvent, on_two_arguments)  # type: ignore[arg-type]
    connection.on(ChatEvent)(on_join)  # type: ignore[arg-type]
    connection.once(ChatEvent, on_join)  # type: ignore[arg-type]
    connection.once(ChatEvent)(on_join)  # type: ignore[arg-type]
    connection.remove_listener(ChatEvent, on_join)  # type: ignore[arg-type]
    connection.on(
        StreamDataEvent,
        lambda event: on_present_data(event.data)  # type: ignore[arg-type]
    )


async def test_right_listeners_pass_type_check(
    connection: RoRConnection
) -> None:
    received: list[object] = []

    def on_any(event: Event) -> None:
        received.append(event)

    @connection.on(ChatEvent)
    def on_chat(event: ChatEvent) -> None:
        received.append(event.message)

    @connection.once(ChatEvent)
    async def on_first_chat(event: ChatEvent) -> None:
        received.append(event.uid)

    assert connection.on(ChatEvent, on_any) is on_any
    first, second = ChatEvent(UID, 'first'), ChatEvent(UID, 'second')

    connection._emit(first)
    await connection._event_emitter.wait_for_complete()
    assert received == ['first', first, UID]

    received.clear()
    connection.remove_listener(ChatEvent, on_any)
    connection._emit(second)
    await connection._event_emitter.wait_for_complete()
    assert received == ['second']


def test_each_event_has_one_class() -> None:
    event_types = Event.__subclasses__()

    assert [event_type.type for event_type in event_types] == [
        *RoRClientEvent
    ]


def test_events_are_frozen() -> None:
    event = ChatEvent(UID, 'hello')

    with pytest.raises(dataclasses.FrozenInstanceError):
        event.message = 'bye'  # type: ignore[misc]


def get_messages(
    caplog: pytest.LogCaptureFixture,
    tag: str
) -> Iterator[str]:
    """Get the logged messages that start with a tag"""
    return (
        record.message for record in caplog.records
        if record.message.startswith(tag)
    )


def test_emit_is_logged_except_frame_steps(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connection.on(ChatEvent, lambda _: None)

    connection._emit(FrameStepEvent(0.05))
    connection._emit(ChatEvent(UID, 'hello'))

    assert [*get_messages(caplog, '[EMIT]')] == [
        "[EMIT] event='chat' listeners=1"
    ]


@pytest.mark.parametrize('method', ['on', 'once'])
@pytest.mark.parametrize('is_decorator', [False, True])
async def test_listener_error_is_logged(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture,
    method: str,
    is_decorator: bool
) -> None:
    received: list[str] = []
    sync_error, async_error = RuntimeError('sync'), KeyError('async')

    def fail(_: ChatEvent) -> None:
        raise sync_error

    async def fail_async(_: ChatEvent) -> None:
        await asyncio.sleep(0)
        raise async_error

    register = getattr(connection, method)
    for listener in (fail, fail_async):
        if is_decorator:
            assert register(ChatEvent)(listener) is listener
        else:
            assert register(ChatEvent, listener) is listener
    connection.on(ChatEvent, lambda event: received.append(event.message))

    connection._emit(ChatEvent(UID, 'hello'))
    await connection._event_emitter.wait_for_complete()
    await asyncio.sleep(0)  # The task reports the error in a callback.

    assert received == ['hello']
    records = [
        record for record in caplog.records
        if record.levelno >= logging.ERROR
    ]
    for record, error, name in zip(
        records,
        (sync_error, async_error),
        (fail.__qualname__, fail_async.__qualname__),
        strict=True
    ):
        assert record.message == (
            f"[EVENT] error={error!r} event='chat' "
            f'listener={name!r}'
        )
        assert record.exc_info is not None
        assert record.exc_info[1] is error


async def test_cancelled_listener_is_not_an_error(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    async def wait(_: ChatEvent) -> None:
        await asyncio.Event().wait()

    connection.on(ChatEvent, wait)
    connection._emit(ChatEvent(UID, 'hello'))
    (task,) = connection._event_emitter._waiting
    task.cancel()
    await connection._event_emitter.wait_for_complete()
    await asyncio.sleep(0)

    assert connection._event_emitter.complete
    # asyncio would log an error in the callback of the task.
    assert all(record.levelno < logging.ERROR for record in caplog.records)


@pytest.mark.filterwarnings('ignore:coroutine .* was never awaited')
def test_listener_that_cannot_start_is_logged(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    async def listen(_: ChatEvent) -> None: ...

    connection.on(ChatEvent, listen)
    connection._emit(ChatEvent(UID, 'hello'))  # No event loop is running.

    (message,) = get_messages(caplog, '[EVENT] error')
    assert 'no running event loop' in message


async def test_listener_without_a_name(
    connection: RoRConnection,
    caplog: pytest.LogCaptureFixture
) -> None:
    def fail(text: str, _: ChatEvent) -> None:
        raise RuntimeError(text)

    listener = functools.partial(fail, 'broken')
    connection.on(ChatEvent, listener)
    connection._emit(ChatEvent(UID, 'hello'))
    connection.remove_listener(ChatEvent, listener)
    connection._emit(ChatEvent(UID, 'hello'))

    (message,) = get_messages(caplog, '[EVENT] error')
    assert message.endswith("event='chat' listener='partial'")


def test_events_hide_secrets() -> None:
    info = UserInfo(
        unique_id=UID,
        auth_status=AuthStatus.NONE,
        username='player',
        user_token='TOKEN',  # noqa: S106
        server_password='PASSWORD',  # noqa: S106
        language='en-US',
        client_name='RoR',
        client_version='2022.12',
        client_guid='',
        session_type='normal',
        session_options='',
    )

    for event in (
        UserJoinEvent(UID, info),
        UserInfoEvent(UID, info),
        UserLeaveEvent(UID, User(info=info)),
    ):
        for text in (str(event), repr(event), pformat(event)):
            assert 'player' in text
            assert 'TOKEN' not in text
            assert 'PASSWORD' not in text
