import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands
from discord.ext import commands

from ror_server_bot.config import RoRClientConfig, ServerConfig, UserConfig
from ror_server_bot.discord_bridge import DiscordBridge
from ror_server_bot.log.logger import ClientFilter
from ror_server_bot.ror_bot import ClientSupervisor

GUILD_ID = 100
CHANNEL_ID = 200
OTHER_CHANNEL_ID = 201
UNLINKED_CHANNEL_ID = 300
USER_ID = 55

DISCORD_EPOCH_MS = 1_420_070_400_000


def make_supervisor(client_id: str) -> ClientSupervisor:
    """A supervisor that never connects"""
    return ClientSupervisor(
        RoRClientConfig(
            id=client_id,
            enabled=True,
            server=ServerConfig(host='127.0.0.1'),
            user=UserConfig(),
        ),
        Path('missing')
    )


def make_http_error(status: int = 403) -> discord.HTTPException:
    response = SimpleNamespace(status=status, reason='Forbidden')
    return discord.HTTPException(cast(Any, response), 'Missing Access')


@pytest.fixture
def bridge() -> DiscordBridge:
    """A bridge with two linked channels"""
    return DiscordBridge('SECRET', GUILD_ID, {
        CHANNEL_ID: make_supervisor('first'),
        OTHER_CHANNEL_ID: make_supervisor('second'),
    })


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    """The log, whose records have the client that they belong to"""
    caplog.set_level(logging.INFO, 'ror_server_bot')
    caplog.handler.addFilter(ClientFilter())
    return caplog


def get_lines(
    caplog: pytest.LogCaptureFixture,
    level: int
) -> list[tuple[str, str]]:
    """Get the client and the text of each line at a level"""
    return [
        (record.client, record.message)  # type: ignore[attr-defined]
        for record in caplog.records if record.levelno == level
    ]


async def finish_listeners() -> None:
    """Wait for the tasks in which discord.py calls listeners"""
    async with asyncio.timeout(5):
        while tasks := asyncio.all_tasks() - {asyncio.current_task()}:
            await asyncio.wait(tasks)


# Connecting


class StubDiscord:
    """Replaces what a `commands.Bot` does on the network"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.login = AsyncMock()
        self.connect = AsyncMock()
        self.close = AsyncMock()
        self.sync = AsyncMock()
        for name in ('login', 'connect', 'close'):
            monkeypatch.setattr(commands.Bot, name, getattr(self, name))
        monkeypatch.setattr(app_commands.CommandTree, 'sync', self.sync)
        self.delays: list[int] = []
        monkeypatch.setattr(
            'ror_server_bot.discord_bridge.bridge.get_retry_delay',
            self._get_delay
        )

    def _get_delay(self, _interval: float, failures: int) -> float:
        self.delays.append(failures)
        return 0


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> StubDiscord:
    return StubDiscord(monkeypatch)


async def test_connects_and_syncs_to_the_guild(
    bridge: DiscordBridge,
    stub: StubDiscord,
    lines: pytest.LogCaptureFixture
) -> None:
    await bridge.run()

    stub.login.assert_awaited_once_with('SECRET')
    (call,) = stub.sync.await_args_list
    assert call.kwargs['guild'].id == GUILD_ID
    stub.connect.assert_awaited_once_with()
    stub.close.assert_awaited_once_with()
    assert not lines.records


@pytest.mark.parametrize('error', [
    make_http_error(503),
    OSError('no network'),
    TimeoutError(),
    # What `connect` raises if its first attempt fails.
    AttributeError('sequence'),
])
@pytest.mark.parametrize('method', ['login', 'connect'])
async def test_connection_is_tried_again(
    bridge: DiscordBridge,
    stub: StubDiscord,
    lines: pytest.LogCaptureFixture,
    *,
    method: str,
    error: Exception
) -> None:
    getattr(stub, method).side_effect = [error, error, None]

    await bridge.run()

    assert stub.login.await_count == 3
    assert stub.close.await_count == 3
    assert stub.delays == [1, 2]
    assert stub.connect.await_count == (1 if method == 'login' else 3)
    assert len(get_lines(lines, logging.WARNING)) == 2


@pytest.mark.parametrize(('seconds', 'expected'), [(0, [1, 2]), (60, [1, 1])])
async def test_stable_connection_ends_the_row_of_failures(
    bridge: DiscordBridge,
    stub: StubDiscord,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seconds: int,
    expected: list[int]
) -> None:
    now = 0
    bot: Any = SimpleNamespace(user='bot', get_guild=lambda _: None)

    async def connect() -> None:
        nonlocal now
        if stub.connect.await_count == 3:
            return
        await bridge._on_ready(bot)
        now += seconds
        raise OSError

    monkeypatch.setattr(
        'ror_server_bot.discord_bridge.bridge.time',
        SimpleNamespace(monotonic=lambda: now)
    )
    stub.connect.side_effect = connect

    await bridge.run()

    assert stub.delays == expected


@pytest.mark.parametrize(('method', 'error', 'expected'), [
    pytest.param(
        'login',
        discord.LoginFailure('Improper token has been passed.'),
        'refused the token',
        id='token'
    ),
    pytest.param(
        'connect',
        discord.PrivilegedIntentsRequired(None),
        'Message Content Intent',
        id='intent'
    ),
])
async def test_refusal_ends_only_the_bridge(
    bridge: DiscordBridge,
    stub: StubDiscord,
    lines: pytest.LogCaptureFixture,
    *,
    method: str,
    error: Exception,
    expected: str
) -> None:
    getattr(stub, method).side_effect = error

    await bridge.run()

    ((_, line),) = get_lines(lines, logging.ERROR)
    assert expected in line
    assert 'SECRET' not in lines.text
    stub.login.assert_awaited_once()
    stub.close.assert_awaited_once()


async def test_connects_without_slash_commands(
    bridge: DiscordBridge,
    stub: StubDiscord,
    lines: pytest.LogCaptureFixture
) -> None:
    stub.sync.side_effect = make_http_error()

    await bridge.run()

    stub.connect.assert_awaited_once_with()
    ((_, line),) = get_lines(lines, logging.ERROR)
    assert 'Could not register the slash commands' in line


async def test_rate_limited_sync_does_not_hold_up_the_connection(
    bridge: DiscordBridge,
    stub: StubDiscord,
    lines: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(**_: object) -> None:
        await asyncio.get_running_loop().create_future()

    monkeypatch.setattr(
        'ror_server_bot.discord_bridge.bridge.SYNC_TIMEOUT_SEC',
        0.01
    )
    stub.sync.side_effect = hang

    async with asyncio.timeout(5):
        await bridge.run()

    stub.connect.assert_awaited_once_with()
    ((_, line),) = get_lines(lines, logging.ERROR)
    assert 'Could not register the slash commands' in line


async def test_exit_does_not_wait_for_discord(
    bridge: DiscordBridge,
    stub: StubDiscord,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(*_: object) -> None:
        await asyncio.get_running_loop().create_future()

    monkeypatch.setattr(
        'ror_server_bot.discord_bridge.bridge.CLOSE_TIMEOUT_SEC',
        0.01
    )
    stub.connect.side_effect = hang
    stub.close.side_effect = hang
    async with asyncio.timeout(5):
        async with asyncio.TaskGroup() as tg:
            task = tg.create_task(bridge.run())
            while not stub.connect.await_count:
                await asyncio.sleep(0)
            task.cancel()

    assert task.cancelled()
    stub.close.assert_awaited_once()


# Startup line


def make_channel(
    kind: type = discord.TextChannel,
    **permissions: bool
) -> MagicMock:
    channel = MagicMock(spec=kind)
    channel.permissions_for.return_value = discord.Permissions(
        **{'view_channel': True, 'send_messages': True} | permissions
    )
    return channel


def make_guild(
    channels: dict[int, MagicMock],
    guild_id: int = GUILD_ID,
    *,
    unavailable: bool = False
) -> Any:
    return SimpleNamespace(
        id=guild_id,
        unavailable=unavailable,
        me=None,
        get_channel=channels.get
    )


@pytest.mark.parametrize('event', ['guild_available', 'guild_join'])
async def test_startup_line_is_posted_once(
    bridge: DiscordBridge,
    lines: pytest.LogCaptureFixture,
    event: str
) -> None:
    bot = await bridge._create_bot()
    # `login` sets this.
    bot.loop = asyncio.get_running_loop()
    channels = {CHANNEL_ID: make_channel(), OTHER_CHANNEL_ID: make_channel()}

    bot.dispatch(event, make_guild(channels, GUILD_ID + 1))
    await finish_listeners()
    for channel in channels.values():
        channel.send.assert_not_called()

    for _ in range(2):
        bot.dispatch(event, make_guild(channels))
        await finish_listeners()

    for channel, name in zip(
        channels.values(),
        ('first', 'second'),
        strict=True
    ):
        channel.send.assert_awaited_once_with(
            f'[info] The bot has started. This channel is linked to {name}'
        )
    assert not get_lines(lines, logging.ERROR)


@pytest.mark.parametrize(('channel', 'expected'), [
    pytest.param(None, 'has no channel 200', id='missing'),
    pytest.param(
        make_channel(discord.CategoryChannel),
        'channel 200 is not one for messages',
        id='kind'
    ),
    pytest.param(
        make_channel(send_messages=False),
        'needs the View Channel and Send Messages permissions',
        id='send'
    ),
    pytest.param(
        make_channel(view_channel=False),
        'needs the View Channel and Send Messages permissions',
        id='view'
    ),
    pytest.param(
        make_channel(),
        'Could not send to the Discord channel 200',
        id='failed'
    ),
])
async def test_bad_channel_does_not_affect_the_other(
    bridge: DiscordBridge,
    lines: pytest.LogCaptureFixture,
    channel: MagicMock | None,
    expected: str
) -> None:
    good_channel = make_channel()
    channels = {OTHER_CHANNEL_ID: good_channel}
    if channel is not None:
        channel.send = AsyncMock(side_effect=make_http_error())
        channels[CHANNEL_ID] = channel

    await bridge._on_guild(make_guild(channels))

    ((client, line),) = get_lines(lines, logging.ERROR)
    assert client == 'first'
    assert expected in line
    good_channel.send.assert_awaited_once()


@pytest.mark.parametrize(('guild', 'has_error'), [
    pytest.param(None, True, id='missing'),
    pytest.param(make_guild({}, unavailable=True), True, id='unavailable'),
    pytest.param(make_guild({}), False, id='available'),
])
async def test_guild_is_checked_when_ready(
    bridge: DiscordBridge,
    lines: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    *,
    guild: Any,
    has_error: bool
) -> None:
    bot = await bridge._create_bot()
    # `login` sets this.
    bot.loop = asyncio.get_running_loop()
    monkeypatch.setattr(bot, 'get_guild', {GUILD_ID: guild}.get)
    bot.dispatch('ready')
    await finish_listeners()

    errors = get_lines(lines, logging.ERROR)
    assert len(errors) == has_error
    if has_error:
        assert 'The Discord server 100 is unavailable' in errors[0][1]


async def test_no_linked_channels(
    stub: StubDiscord,
    lines: pytest.LogCaptureFixture
) -> None:
    await DiscordBridge('SECRET', GUILD_ID, {}).run()

    ((_, line),) = get_lines(lines, logging.WARNING)
    assert 'nothing is linked to Discord' in line


# Commands


class CommandTester:
    """Calls commands of a real `commands.Bot` in both forms, and collects
    the answers"""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.answers: list[tuple[str, bool]] = []
        """The text of each answer, and whether only the caller sees it"""

    async def send(
        self,
        text: str,
        channel_id: int = CHANNEL_ID,
        guild_id: int | None = GUILD_ID
    ) -> None:
        """Send a message to a channel, or a private one without a guild"""
        message = MagicMock(spec=discord.Message)
        message.content = text
        message.author.bot = False
        message.author.id = USER_ID
        message.channel.id = channel_id
        message.guild = guild_id and SimpleNamespace(id=guild_id)
        await self.bot.on_message(message)
        await finish_listeners()

    async def call_slash(
        self,
        name: str,
        channel_id: int = CHANNEL_ID
    ) -> None:
        """Call a slash command"""
        user = {
            'id': str(USER_ID),
            'username': 'user',
            'discriminator': '0',
            'avatar': None,
        }
        # Discord takes an answer for a few minutes, counted from the id.
        now = int(time.time() * 1000) - DISCORD_EPOCH_MS
        interaction: discord.Interaction[Any] = discord.Interaction(
            data=cast(Any, {
                'id': str(now << 22),
                'application_id': '1',
                'type': discord.InteractionType.application_command.value,
                'token': '',
                'version': 1,
                'guild_id': str(GUILD_ID),
                'channel': {
                    'id': str(channel_id),
                    'type': discord.ChannelType.text.value,
                    'name': 'channel',
                    'position': 0,
                },
                'member': {
                    'user': user,
                    'roles': [],
                    'joined_at': None,
                    'flags': 0,
                    'permissions': '0',
                },
                'data': {
                    'id': '1',
                    'name': name,
                    'type': discord.AppCommandType.chat_input.value,
                    'guild_id': str(GUILD_ID),
                },
                'attachment_size_limit': 0,
            }),
            state=self.bot._connection
        )
        await self.bot.tree._call(interaction)
        await finish_listeners()


@pytest.fixture
async def tester(
    bridge: DiscordBridge,
    stub: StubDiscord,
    monkeypatch: pytest.MonkeyPatch
) -> CommandTester:
    """The commands of a bridge, as if it had logged in"""
    bot = await bridge._create_bot()
    # `login` sets these.
    bot.loop = asyncio.get_running_loop()
    bot._connection.user = discord.ClientUser(
        state=bot._connection,
        data=cast(Any, {
            'id': '1',
            'username': 'bot',
            'discriminator': '0',
            'avatar': None,
        })
    )
    await bridge._sync_commands(bot)
    tester = CommandTester(bot)

    async def send(
        _ctx: object,
        content: str,
        *,
        ephemeral: bool = False
    ) -> None:
        tester.answers.append((content, ephemeral))

    monkeypatch.setattr(commands.Context, 'send', send)
    return tester


async def test_help_in_both_forms(
    tester: CommandTester,
    lines: pytest.LogCaptureFixture
) -> None:
    await tester.send('!help')
    await tester.call_slash('help')

    assert tester.answers == [('**!help** Lists these commands', False)] * 2
    assert get_lines(lines, logging.INFO) == [
        ('first', f'[CMD] Discord user {USER_ID} called !help'),
        ('first', f'[CMD] Discord user {USER_ID} called /help'),
    ]


async def test_help_lists_every_command(tester: CommandTester) -> None:
    class OtherCog(commands.Cog):
        @commands.hybrid_command(  # type: ignore[arg-type]
            description='x' * 90
        )
        async def zeta(self, ctx: commands.Context[Any]) -> None:
            """Do nothing"""

        @commands.hybrid_command(  # type: ignore[arg-type]
            description='y' * 90
        )
        async def alpha(self, ctx: commands.Context[Any]) -> None:
            """Do nothing"""

    await tester.bot.add_cog(OtherCog())
    await tester.send('!help')

    ((text, _),) = tester.answers
    assert text.splitlines() == [
        '**!help** Lists these commands',
        f'**!zeta** {"x" * 90}',
        f'**!alpha** {"y" * 90}',
    ]


async def test_long_help_is_split(tester: CommandTester) -> None:
    async def callback(self: commands.Cog, ctx: Any) -> None:
        """Do nothing"""

    cog = type('ManyCog', (commands.Cog,), {
        f'cmd{number}': commands.command(
            name=f'cmd{number}',
            description='x' * 90
        )(callback)
        for number in range(40)
    })()
    await tester.bot.add_cog(cog)
    await tester.send('!help')

    assert len(tester.answers) > 1
    assert all(len(text) <= 2000 for text, _ in tester.answers)
    assert sum(len(text.splitlines()) for text, _ in tester.answers) == 41


@pytest.mark.parametrize(('channel_id', 'guild_id'), [
    pytest.param(UNLINKED_CHANNEL_ID, GUILD_ID, id='unlinked'),
    pytest.param(CHANNEL_ID, GUILD_ID + 1, id='other-guild'),
    pytest.param(CHANNEL_ID, None, id='private'),
])
async def test_message_command_elsewhere_is_ignored(
    tester: CommandTester,
    lines: pytest.LogCaptureFixture,
    channel_id: int,
    guild_id: int | None
) -> None:
    await tester.send('!help', channel_id, guild_id)

    assert not tester.answers
    assert not lines.records


async def test_slash_command_elsewhere_is_refused(
    tester: CommandTester,
    lines: pytest.LogCaptureFixture
) -> None:
    await tester.call_slash('help', UNLINKED_CHANNEL_ID)

    assert tester.answers == [
        ('Use this command in the channel of a game server.', True),
    ]
    assert not lines.records


@pytest.mark.parametrize('text', ['hello', '!unknown', '! help'])
async def test_other_messages_are_ignored(
    tester: CommandTester,
    lines: pytest.LogCaptureFixture,
    text: str
) -> None:
    await tester.send(text)

    assert not tester.answers
    assert not lines.records


async def test_failed_command_is_logged(
    tester: CommandTester,
    lines: pytest.LogCaptureFixture
) -> None:
    class BrokenCog(commands.Cog):
        @commands.hybrid_command()  # type: ignore[arg-type]
        async def broken(self, ctx: commands.Context[Any]) -> None:
            """Fail"""
            raise RuntimeError('reason')

    await tester.bot.add_cog(BrokenCog())
    tester.bot.tree.copy_global_to(guild=discord.Object(GUILD_ID))
    await tester.send('!broken', OTHER_CHANNEL_ID)
    await tester.call_slash('broken', OTHER_CHANNEL_ID)

    answer = '[error] The command failed. See the log of the bot.'
    assert tester.answers == [(answer, False)] * 2
    assert get_lines(lines, logging.ERROR) == [
        ('second', '[CMD] The Discord command broken failed'),
    ] * 2
    assert 'reason' in lines.text


async def test_commands_are_registered_in_the_guild(
    tester: CommandTester
) -> None:
    guild = discord.Object(GUILD_ID)
    assert [
        command.name for command in tester.bot.tree.get_commands(guild=guild)
    ] == ['help']


async def test_message_text_is_requested(tester: CommandTester) -> None:
    assert tester.bot.intents.message_content


async def test_mentions_never_ping(tester: CommandTester) -> None:
    mentions = tester.bot.allowed_mentions
    assert mentions is not None
    assert mentions.to_dict() == {'parse': []}
