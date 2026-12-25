from functools import wraps
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from ror_server_bot.ror_bot.commands import (
    command,
    CommandContext,
    CommandRegistry,
    CommandSpec,
)
from ror_server_bot.ror_bot.enums import AuthStatus
from ror_server_bot.ror_bot.user import User

STAFF = AuthStatus.MOD | AuthStatus.ADMIN


class Commands:
    @command('ping', description='Pings the bot.')
    async def _ping(self, ctx: CommandContext) -> None:
        await ctx.reply('pong')

    @command('brb', aliases=('afk', 'gtg'), description='Sets your status.')
    async def _status(self, ctx: CommandContext) -> None:
        await ctx.reply(f'status: {ctx.name}')

    @command(
        'record',
        usage='<start|stop> [sid]',
        description='Manages recordings.',
        requires=STAFF,
        min_args=1,
        max_args=2,
        cooldown=5,
    )
    async def _record(self, ctx: CommandContext) -> None:
        await ctx.reply(' '.join(ctx.args))

    async def not_a_command(self, ctx: CommandContext) -> None:
        raise AssertionError


@pytest.fixture
def registry() -> CommandRegistry:
    return CommandRegistry(Commands)


@pytest.fixture
def client() -> Mock:
    return Mock(send_chat_lines=AsyncMock())


def test_registry_lists_commands_in_order(registry: CommandRegistry) -> None:
    assert [spec.name for spec in registry] == ['ping', 'brb', 'record']


def test_spec_holds_the_declaration(registry: CommandRegistry) -> None:
    assert registry.get('record') == CommandSpec(
        name='record',
        handler=Commands._record,
        usage='<start|stop> [sid]',
        description='Manages recordings.',
        aliases=(),
        requires=STAFF,
        min_args=1,
        max_args=2,
        cooldown=5,
    )


def test_spec_defaults(registry: CommandRegistry) -> None:
    spec = registry.get('ping')
    assert spec is not None
    assert spec.usage == ''
    assert spec.aliases == ()
    assert spec.requires is AuthStatus.NONE
    assert (spec.min_args, spec.max_args) == (0, 0)
    assert spec.cooldown is None


def test_command_returns_the_function() -> None:
    async def handler(self: Any, ctx: CommandContext) -> None:
        """Do nothing"""

    assert command('test', description='')(handler) is handler


def test_command_rejects_a_second_declaration() -> None:
    with pytest.raises(TypeError, match='already handles a command'):
        command('pong', description='')(Commands._ping)


def test_command_rejects_a_handler_without_a_name() -> None:
    async def _(self: Any, ctx: CommandContext) -> None:
        """Do nothing"""

    with pytest.raises(ValueError, match='needs its own name'):
        command('test', description='')(_)


@pytest.mark.parametrize(('kwargs', 'message'), [
    pytest.param({'name': ''}, 'one word', id='empty name'),
    pytest.param({'name': 'move bot'}, 'one word', id='two words'),
    pytest.param({'aliases': ('a b',)}, 'one word', id='alias'),
    pytest.param({'min_args': -1}, 'min_args', id='negative minimum'),
    pytest.param({'min_args': 1}, 'max_args', id='minimum over maximum'),
    pytest.param({'cooldown': -1}, 'cooldown', id='negative cooldown'),
])
def test_command_rejects_invalid_spec(
    kwargs: dict[str, Any],
    message: str
) -> None:
    async def handler(self: Any, ctx: CommandContext) -> None:
        """Do nothing"""

    with pytest.raises(ValueError, match=message):
        command(**{'name': 'test', 'description': '', **kwargs})(handler)


def test_max_args_can_be_unlimited() -> None:
    class Unlimited:
        @command('say', description='', min_args=1, max_args=None)
        async def _say(self, ctx: CommandContext) -> None:
            """Do nothing"""

    spec = CommandRegistry(Unlimited).get('say')
    assert spec is not None
    assert spec.max_args is None


@pytest.mark.parametrize(('name', 'aliases', 'used_by'), [
    pytest.param('ping', (), '_ping', id='name and name'),
    pytest.param('PING', (), '_ping', id='different case'),
    pytest.param('afk', (), '_status', id='name and alias'),
    pytest.param('test', ('ping',), '_ping', id='alias and name'),
    pytest.param('test', ('afk',), '_status', id='alias and alias'),
    pytest.param('test', ('test',), '_duplicate', id='own alias'),
])
def test_registry_rejects_duplicates(
    name: str,
    aliases: tuple[str, ...],
    used_by: str
) -> None:
    class Duplicate(Commands):
        @command(name, aliases=aliases, description='')
        async def _duplicate(self, ctx: CommandContext) -> None:
            """Do nothing"""

    message = rf'_duplicate.* already used by .*\.{used_by} '
    with pytest.raises(ValueError, match=message):
        CommandRegistry(Duplicate)


def test_registry_rejects_a_decorator_above_command() -> None:
    def outer(func: Any) -> Any:
        @wraps(func)
        async def wrapper(*args: Any) -> None:
            await func(*args)

        return wrapper

    class Wrapped:
        @outer
        @command('test', description='')
        async def _test(self, ctx: CommandContext) -> None:
            """Do nothing"""

    with pytest.raises(TypeError, match='decorator above'):
        CommandRegistry(Wrapped)


def test_subclass_overrides_a_command() -> None:
    class Override(Commands):
        @command('ping', description='Another ping.')
        async def _ping(self, ctx: CommandContext) -> None:
            """Do nothing"""

    registry = CommandRegistry(Override)
    spec = registry.get('ping')
    assert spec is not None
    assert spec.handler is Override._ping
    assert [spec.name for spec in registry] == ['ping', 'brb', 'record']


@pytest.mark.parametrize('name', ['brb', 'afk', 'gtg', 'AFK', 'Brb'])
def test_get_by_name_or_alias(registry: CommandRegistry, name: str) -> None:
    spec = registry.get(name)
    assert spec is not None
    assert spec.name == 'brb'


@pytest.mark.parametrize('name', ['', '_-', 'not_a_command', '_ping'])
def test_get_unknown_name(registry: CommandRegistry, name: str) -> None:
    assert registry.get(name) is None


async def test_handler_replies_through_the_client(
    registry: CommandRegistry,
    client: Mock
) -> None:
    spec = registry.get('afk')
    assert spec is not None

    ctx = CommandContext(
        client=client,
        user=Mock(spec=User),
        name='afk',
        args=[],
    )
    await spec.handler(Commands(), ctx)

    client.send_chat_lines.assert_awaited_once_with('status: afk')
