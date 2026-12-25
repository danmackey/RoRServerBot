import asyncio
import logging
from typing import NamedTuple
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ror_server_bot.ror_bot import dispatcher as dispatcher_module
from ror_server_bot.ror_bot.commands import (
    command,
    CommandContext,
    CommandError,
    CommandRegistry,
    InvalidArgumentsError,
)
from ror_server_bot.ror_bot.dispatcher import CommandDispatcher
from ror_server_bot.ror_bot.enums import AuthStatus
from ror_server_bot.ror_bot.ror_connection import SERVER_UID
from ror_server_bot.ror_bot.stream_recorder import StreamRecordingError
from ror_server_bot.ror_bot.user import User
from ror_server_bot.ror_bot.user_registry import UserNotFoundError

UID = 8
STAFF = AuthStatus.MOD | AuthStatus.ADMIN

ERRORS = {
    'arguments': InvalidArgumentsError(),
    'value': ValueError('bad'),
    'command': CommandError('Not now'),
    'recording': StreamRecordingError('ERROR-NO_RECORDING_FOUND'),
    'bug': KeyError('oops'),
}


class Client:
    """Records the calls of its handlers and the replies"""

    def __init__(self, auth: AuthStatus = AuthStatus.NONE) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.send_chat_lines = AsyncMock()
        self.send_error_reply = AsyncMock()
        self.user = Mock(spec=User, unique_id=UID, auth_status=auth)
        self.server = Mock(users=MagicMock())
        self.server.users.__getitem__.side_effect = self._get_user

    def _get_user(self, uid: int) -> User:
        # The server is no user, so the dispatcher must not look it up.
        assert uid != SERVER_UID
        if uid != UID:
            raise UserNotFoundError(uid)
        return self.user

    @command('ping', description='Pings the bot.')
    async def _ping(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))
        await ctx.reply('pong')

    @command('brb', aliases=('AFK',), description='Sets your status.')
    async def _status(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))
        await ctx.reply(ctx.name)

    @command(
        'record',
        usage='<start|stop> [sid]',
        description='Manages recordings.',
        requires=STAFF,
        min_args=1,
        max_args=2,
    )
    async def _record(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))
        await ctx.reply('recording')

    @command('tell', description='', min_args=1, max_args=None)
    async def _tell(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))
        await ctx.reply('told')

    @command('fail', usage='<how>', description='', max_args=1)
    async def _fail(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))
        raise ERRORS[ctx.args[0]]

    @command('slow', description='', cooldown=30)
    async def _slow(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))

    @command('free', description='', cooldown=0)
    async def _free(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))

    @command('secret', description='', hidden=True)
    async def _secret(self, ctx: CommandContext) -> None:
        self.calls.append((ctx.name, ctx.args))
        await ctx.reply('found')


REGISTRY = CommandRegistry(Client)

NO_PERMISSION = 'You do not have permission to do that'
RECORD_USAGE = 'Usage: >record <start|stop> [sid]'


class Case(NamedTuple):
    line: str
    reply: str
    call: tuple[str, list[str]] | None = None
    """The name and arguments that the handler gets, if it is called."""
    auth: AuthStatus = AuthStatus.NONE
    is_error: bool = True


def make_dispatcher(client: Client, prefix: str = '>') -> CommandDispatcher:
    """A dispatcher for the commands of the stub client"""
    return CommandDispatcher(client, REGISTRY, prefix)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _no_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dispatcher_module, 'REPLY_DELAY_SEC', 0)


@pytest.mark.parametrize('case', [
    # Parsing
    Case('>ping', 'pong', ('ping', []), is_error=False),
    Case('>PiNg  ', 'pong', ('ping', []), is_error=False),
    Case('>afk', 'afk', ('afk', []), is_error=False),
    Case('>secret', 'found', ('secret', []), is_error=False),
    Case('>tell  a   B', 'told', ('tell', ['a', 'B']), is_error=False),
    # Argument counts
    Case('>ping 1', 'Usage: >ping'),
    Case('>AFK 1', 'Usage: >afk'),
    Case('>tell', 'Usage: >tell'),
    Case('>record', RECORD_USAGE, auth=AuthStatus.MOD),
    Case('>record a b c', RECORD_USAGE, auth=AuthStatus.MOD),
    # Permissions, which come before the argument count
    Case('>record start', NO_PERMISSION),
    Case('>record', NO_PERMISSION),
    Case('>record start', NO_PERMISSION, auth=AuthStatus.RANKED),
    Case(
        '>record start',
        'recording',
        ('record', ['start']),
        auth=AuthStatus.MOD,
        is_error=False
    ),
    Case(
        '>record start 5',
        'recording',
        ('record', ['start', '5']),
        auth=AuthStatus.ADMIN | AuthStatus.RANKED,
        is_error=False
    ),
    # Errors in a handler
    Case('>fail arguments', 'Usage: >fail <how>', ('fail', ['arguments'])),
    Case('>fail value', 'Usage: >fail <how>', ('fail', ['value'])),
    Case('>fail command', 'Not now', ('fail', ['command'])),
    Case(
        '>fail recording',
        'ERROR-NO_RECORDING_FOUND',
        ('fail', ['recording'])
    ),
    Case('>fail bug', 'Something went wrong with >fail', ('fail', ['bug'])),
], ids=lambda case: f'{case.line} {case.auth.auth_str}'.strip())
async def test_dispatch(case: Case) -> None:
    client = Client(case.auth)

    await make_dispatcher(client).dispatch(UID, case.line)

    assert client.calls == ([] if case.call is None else [case.call])
    if case.is_error:
        client.send_error_reply.assert_awaited_once_with(UID, case.reply)
        client.send_chat_lines.assert_not_awaited()
    else:
        client.send_chat_lines.assert_awaited_once_with(case.reply)
        client.send_error_reply.assert_not_awaited()


@pytest.mark.parametrize(('uid', 'line'), [
    pytest.param(SERVER_UID, '>ping', id='server'),
    pytest.param(99, '>ping', id='unknown user'),
    pytest.param(99, '>nope', id='unknown user and command'),
    pytest.param(UID, 'ping', id='no prefix'),
    pytest.param(UID, ' >ping', id='prefix later in the line'),
    pytest.param(UID, '>', id='prefix only'),
    pytest.param(UID, '> ping', id='space after the prefix'),
    pytest.param(UID, '>_-', id='unknown command'),
    pytest.param(UID, '>!kick 5 x', id='server command'),
])
async def test_ignored_lines(uid: int, line: str) -> None:
    client = Client()

    await make_dispatcher(client).dispatch(uid, line)

    assert client.calls == []
    client.send_chat_lines.assert_not_awaited()
    client.send_error_reply.assert_not_awaited()


async def test_only_unexpected_errors_log_a_traceback(
    caplog: pytest.LogCaptureFixture
) -> None:
    dispatcher = make_dispatcher(Client(AuthStatus.MOD))

    for error in ERRORS:
        await dispatcher.dispatch(UID, f'>fail {error}')

    (record,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert record.exc_info is not None
    assert record.exc_info[1] is ERRORS['bug']


async def test_unknown_commands_are_logged_at_debug(
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    await make_dispatcher(Client()).dispatch(UID, '>_-')

    (record,) = [r for r in caplog.records if "'>_-'" in r.getMessage()]
    assert record.levelno == logging.DEBUG


async def test_player_text_cannot_add_log_lines(
    caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    for line in ('>x\nfake', '>ping x\nfake', '>help x\nfake'):
        await make_dispatcher(Client()).dispatch(UID, line)

    assert caplog.messages
    assert not any('\n' in message for message in caplog.messages)


async def test_prefix_can_have_several_characters() -> None:
    client = Client()

    await make_dispatcher(client, 'bot:').dispatch(UID, 'bot:ping 1')

    client.send_error_reply.assert_awaited_once_with(UID, 'Usage: bot:ping')


class Chat:
    """Sends lines to a dispatcher at set times and records the outcome"""

    def __init__(self) -> None:
        self.time = 1000.0
        self.client = Client()
        self.dispatcher = CommandDispatcher(
            self.client,  # type: ignore[arg-type]
            REGISTRY,
            '>',
            clock=lambda: self.time
        )

    async def send(
        self,
        line: str,
        at: float,
        uid: int = UID,
        auth: AuthStatus = AuthStatus.NONE
    ) -> str | None:
        """Send a line, and return the error reply, `'ran'` or `None`"""
        self.time = 1000 + at
        self.client.calls.clear()
        self.client.send_error_reply.reset_mock()
        user = Mock(spec=User, unique_id=uid, auth_status=auth)
        self.client.server.users = {uid: user}

        await self.dispatcher.dispatch(uid, line)

        if not self.client.send_error_reply.await_args_list:
            return 'ran' if self.client.calls else None
        (call,) = self.client.send_error_reply.await_args_list
        to_uid, reply = call.args
        assert to_uid == uid
        assert isinstance(reply, str)
        return reply


def slow_down(seconds: int) -> str:
    return f'Slow down! Seconds until your next command: {seconds}'


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    monkeypatch.setattr(dispatcher_module, 'DEFAULT_COOLDOWN_SEC', 5)
    return Chat()


async def test_cooldown_warns_once_per_window(chat: Chat) -> None:
    assert await chat.send('>ping', at=0) == 'ran'
    assert await chat.send('>ping', at=0.5) == slow_down(5)
    # The wait covers every command, and refused ones don't extend it.
    assert await chat.send('>afk', at=1) is None
    assert await chat.send('>ping', at=4.9) is None

    assert await chat.send('>ping', at=5) == 'ran'
    assert await chat.send('>ping', at=9.5) == slow_down(1)
    assert await chat.send('>ping', at=9.9) is None


async def test_default_cooldown_and_clock(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    client = Client()
    dispatcher = make_dispatcher(client)
    await dispatcher.dispatch(UID, '>ping')
    await dispatcher.dispatch(UID, '>ping')
    assert len(client.calls) == 1

    monkeypatch.setattr(dispatcher_module, 'DEFAULT_COOLDOWN_SEC', 0.05)
    client = Client()
    dispatcher = make_dispatcher(client)
    await dispatcher.dispatch(UID, '>ping')
    await asyncio.sleep(0.1)
    await dispatcher.dispatch(UID, '>ping')
    assert len(client.calls) == 2


async def test_command_sets_its_own_cooldown(chat: Chat) -> None:
    assert await chat.send('>free', at=0) == 'ran'
    assert await chat.send('>slow', at=0) == 'ran'
    assert await chat.send('>free', at=6) == slow_down(24)
    assert await chat.send('>ping', at=29) is None
    assert await chat.send('>ping', at=30) == 'ran'


@pytest.mark.parametrize('line', ['>ping 1', '>record start', '>fail bug'])
async def test_failed_commands_start_a_cooldown(chat: Chat, line: str) -> None:
    await chat.send(line, at=0)

    assert await chat.send('>ping', at=1) == slow_down(4)


async def test_unknown_commands_are_not_part_of_a_cooldown(
    chat: Chat
) -> None:
    assert await chat.send('>_-', at=0) is None
    assert await chat.send('>ping', at=0) == 'ran'
    assert await chat.send('>_-', at=1) is None
    assert await chat.send('>ping', at=2) == slow_down(3)


@pytest.mark.parametrize(('auth', 'is_exempt'), [
    (AuthStatus.MOD, True),
    (AuthStatus.ADMIN | AuthStatus.RANKED, True),
    (AuthStatus.RANKED, False),
    (AuthStatus.BOT, False),
])
async def test_staff_have_no_cooldown(
    chat: Chat,
    auth: AuthStatus,
    is_exempt: bool
) -> None:
    assert await chat.send('>ping', at=0, auth=auth) == 'ran'

    reply = await chat.send('>ping', at=0, auth=auth)
    assert reply == ('ran' if is_exempt else slow_down(5))


async def test_players_have_separate_cooldowns(chat: Chat) -> None:
    assert await chat.send('>ping', at=0) == 'ran'
    assert await chat.send('>ping', at=0, uid=9) == 'ran'

    chat.dispatcher.forget_user(UID)

    assert await chat.send('>ping', at=1) == 'ran'
    assert await chat.send('>ping', at=1, uid=9) == slow_down(4)


def test_forgets_a_player_without_a_cooldown(chat: Chat) -> None:
    chat.dispatcher.forget_user(99)


@pytest.mark.parametrize(('auth', 'names'), [
    (AuthStatus.NONE, 'ping, brb, AFK, tell, fail, slow, free'),
    (AuthStatus.MOD, 'ping, brb, AFK, record, tell, fail, slow, free'),
])
def test_help_lists_allowed_commands(auth: AuthStatus, names: str) -> None:
    client = Client(auth)

    assert make_dispatcher(client).get_help(client.user) == (
        f'Available commands: {names}\n'
        'Use >help <command> for more info'
    )


@pytest.mark.parametrize(('name', 'expected'), [
    ('Ping', 'Pings the bot.\nUsage: >ping'),
    ('afk', 'Sets your status.\nUsage: >afk'),
    ('record', f'Manages recordings.\n{RECORD_USAGE}'),
])
def test_help_for_a_command(name: str, expected: str) -> None:
    client = Client()
    assert make_dispatcher(client).get_help(client.user, name) == expected


@pytest.mark.parametrize('name', ['!kick', 'secret'])
def test_help_for_an_unknown_or_hidden_command(name: str) -> None:
    client = Client(AuthStatus.ADMIN)
    with pytest.raises(CommandError, match=f'^Invalid command: {name}$'):
        make_dispatcher(client).get_help(client.user, name)
