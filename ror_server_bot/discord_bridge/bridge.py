"""Connects the bot to Discord, where each game server has a channel."""

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

import aiohttp
import discord
from discord.ext import commands

from ror_server_bot.log import log_client
from ror_server_bot.ror_bot import ClientSupervisor
from ror_server_bot.ror_bot.supervisor import (
    get_retry_delay,
    STABLE_CONNECTION_SEC,
)

from .information import InformationCog

logger = logging.getLogger(__name__)

type Context = commands.Context[commands.Bot]

RETRY_SEC = 5
"""The wait after the first failed connection. It doubles after each further
one."""

SYNC_TIMEOUT_SEC = 30.0
"""How long the slash commands can hold up the connection. discord.py waits
for the end of a rate limit, which can take hours."""

CLOSE_TIMEOUT_SEC = 2.0
"""How long the exit waits for Discord."""

REQUEST_ERRORS = (discord.HTTPException, aiohttp.ClientError, OSError)
"""What a request to Discord raises if it fails. A `TimeoutError` is an
`OSError`."""


class WrongChannelError(commands.CheckFailure):
    """Raised when a command is used outside the channels of the game
    servers."""


class DiscordBridge:
    """The bot's side of one Discord server. A problem with Discord never
    reaches the clients of the game servers."""

    def __init__(
        self,
        token: str,
        guild_id: int,
        supervisors: Mapping[int, ClientSupervisor]
    ) -> None:
        """Create a bridge, without connecting yet.

        :param token: The token of the Discord bot.
        :param guild_id: The id of the Discord server.
        :param supervisors: The supervisor of each game server, by the id of
        its Discord channel.
        """
        self._token = token
        self._guild_id = guild_id
        self._supervisors = supervisors
        self._has_started = False
        self._ready_at: float | None = None
        """When the current connection got ready, or None if it didn't."""

    def get_supervisor(self, channel_id: int) -> ClientSupervisor | None:
        """Find the game server that a Discord channel is linked to.

        :param channel_id: The id of the channel.
        :return: The supervisor of its client, or None if the channel isn't
        linked.
        """
        return self._supervisors.get(channel_id)

    async def run(self) -> None:
        """Stay connected to Discord. To disconnect, cancel it.

        It returns if Discord refuses the bot, and tries again after any
        other error. The clients of the game servers keep running.
        """
        if not self._supervisors:
            logger.warning(
                'No enabled client has a discord_channel_id, so nothing is '
                'linked to Discord'
            )

        try:
            await self._run()
        except discord.LoginFailure:
            logger.error(
                'Discord refused the token. The bot runs without Discord. '
                'Check discord_client_token'
            )
        except discord.PrivilegedIntentsRequired:
            logger.error(
                'The bot runs without Discord, because its Discord '
                'application needs the Message Content Intent. Turn it on '
                'in the Discord Developer Portal'
            )
        except Exception:
            logger.exception(
                'The bot runs without Discord after an unexpected error'
            )

    async def _run(self) -> None:
        """Connect, however often it takes.

        :raises LoginFailure: If Discord refuses the token.
        :raises PrivilegedIntentsRequired: If the Discord application lacks
        an intent.
        """
        failures = 0
        while True:
            self._ready_at = None
            # A bot can't be used again after an error.
            bot = await self._create_bot()
            try:
                await bot.login(self._token)
                await self._sync_commands(bot)
                # This reconnects by itself, but only after a first success.
                await bot.connect()
                return
            except (discord.LoginFailure, discord.PrivilegedIntentsRequired):
                raise
            except Exception as exc:
                error = exc
                if (
                    self._ready_at is not None
                    and time.monotonic() - self._ready_at
                    >= STABLE_CONNECTION_SEC
                ):
                    failures = 0
            finally:
                await self._close(bot)

            failures += 1
            delay = get_retry_delay(RETRY_SEC, failures)
            logger.warning(
                'Not connected to Discord: %a. Trying again in %.0f seconds',
                error,
                delay,
                exc_info=None if isinstance(error, REQUEST_ERRORS) else error
            )
            await asyncio.sleep(delay)

    async def _create_bot(self) -> commands.Bot:
        """Create a Discord bot with every command, without logging in."""
        # The bot has no use for voice, so it doesn't need these packages.
        discord.VoiceClient.warn_nacl = False
        discord.VoiceClient.warn_dave = False

        intents = discord.Intents.default()
        # To read the `!` form of the commands.
        intents.message_content = True
        bot = commands.Bot(
            command_prefix='!',
            help_command=None,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )

        async def on_ready() -> None:
            await self._on_ready(bot)

        bot.add_listener(on_ready)
        bot.add_listener(self._on_guild, 'on_guild_available')
        bot.add_listener(self._on_guild, 'on_guild_join')
        bot.add_listener(self._on_command, 'on_command')
        bot.add_listener(self._on_command_error, 'on_command_error')
        bot.add_check(self._check_channel)

        await bot.add_cog(InformationCog())
        return bot

    async def _sync_commands(self, bot: commands.Bot) -> None:
        """Register the slash commands in the Discord server. Global ones
        would take longer to change.

        :param bot: The bot, which has logged in.
        """
        guild = discord.Object(self._guild_id)
        bot.tree.copy_global_to(guild=guild)
        try:
            async with asyncio.timeout(SYNC_TIMEOUT_SEC):
                await bot.tree.sync(guild=guild)
        except REQUEST_ERRORS as exc:
            logger.error(
                'Could not register the slash commands in the Discord server '
                '%d: %a. Check discord_guild_id, and that the bot was invited '
                'with the applications.commands scope',
                self._guild_id,
                exc
            )

    async def _close(self, bot: commands.Bot) -> None:
        """Disconnect from Discord, without holding up the exit.

        :param bot: The bot to close.
        """
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT_SEC):
                await bot.close()
        except Exception as exc:
            logger.warning('Could not close the Discord connection: %a', exc)

    async def _on_ready(self, bot: commands.Bot) -> None:
        """Check that the bot is in the Discord server.

        :param bot: The bot.
        """
        if self._ready_at is None:
            self._ready_at = time.monotonic()
        logger.info('Logged in to Discord as %a', str(bot.user))

        guild = bot.get_guild(self._guild_id)
        if guild is None or guild.unavailable:
            logger.error(
                'The Discord server %d is unavailable, or the bot is not a '
                'member of it. Check discord_guild_id',
                self._guild_id
            )

    async def _on_guild(self, guild: discord.Guild) -> None:
        """Check each channel and post that the bot has started. Discord
        repeats this event when the bot reconnects, and sends it later if the
        server is unavailable at first.

        :param guild: A Discord server that the bot can use.
        """
        if self._has_started or guild.id != self._guild_id:
            return
        self._has_started = True

        for channel_id, supervisor in self._supervisors.items():
            client_id = supervisor.client.id
            with log_client(client_id):
                await self._start_channel(guild, channel_id, client_id)

    async def _start_channel(
        self,
        guild: discord.Guild,
        channel_id: int,
        client_id: str
    ) -> None:
        """Post that the bot has started, or log why it can't.

        :param guild: The Discord server.
        :param channel_id: The id of the channel in the config.
        :param client_id: The id of the client in the config.
        """
        channel = guild.get_channel(channel_id)
        if channel is None:
            logger.error(
                'The Discord server has no channel %d. Check '
                'discord_channel_id',
                channel_id
            )
            return

        if not isinstance(channel, discord.abc.Messageable):
            logger.error(
                'The Discord channel %d is not one for messages',
                channel_id
            )
            return

        permissions = channel.permissions_for(guild.me)
        if not (permissions.view_channel and permissions.send_messages):
            logger.error(
                'The bot needs the View Channel and Send Messages permissions '
                'in the Discord channel %d',
                channel_id
            )
            return

        name = discord.utils.escape_markdown(client_id)
        try:
            await channel.send(
                f'[info] The bot has started. This channel is linked to {name}'
            )
        except REQUEST_ERRORS as exc:
            logger.error(
                'Could not send to the Discord channel %d: %a',
                channel_id,
                exc
            )
        else:
            logger.info('Linked to the Discord channel %d', channel_id)

    def _is_linked(self, ctx: commands.Context[Any]) -> bool:
        """Check if a command was used in the channel of a game server.

        :param ctx: The call of the command.
        """
        return (
            ctx.guild is not None
            and ctx.guild.id == self._guild_id
            and self.get_supervisor(ctx.channel.id) is not None
        )

    def _check_channel(self, ctx: commands.Context[Any]) -> bool:
        """Refuse any command outside the channels of the game servers.

        :param ctx: The call of the command.
        :raises WrongChannelError: If the channel isn't linked.
        """
        if not self._is_linked(ctx):
            raise WrongChannelError(
                'Use this command in the channel of a game server.'
            )
        return True

    async def _on_command(self, ctx: Context) -> None:
        """Log who called a command, and in which form. The `!` form goes
        when nobody uses it anymore.

        :param ctx: The call of the command.
        """
        supervisor = self.get_supervisor(ctx.channel.id)
        if supervisor is None or not self._is_linked(ctx):
            return
        with log_client(supervisor.client.id):
            logger.info(
                '[CMD] Discord user %d called %s%s',
                ctx.author.id,
                '!' if ctx.interaction is None else '/',
                ctx.command
            )

    async def _on_command_error(
        self,
        ctx: Context,
        error: commands.CommandError
    ) -> None:
        """Answer a command that failed.

        :param ctx: The call of the command.
        :param error: Why it failed.
        """
        if isinstance(error, commands.CommandNotFound):
            return

        if isinstance(error, WrongChannelError):
            # Discord shows an error for a slash command without an answer.
            # Other channels can have another bot with the same `!` command.
            if ctx.interaction is not None:
                await ctx.send(str(error), ephemeral=True)
            return

        supervisor = self.get_supervisor(ctx.channel.id)
        assert supervisor is not None, 'The check refuses other channels'
        with log_client(supervisor.client.id):
            logger.error(
                '[CMD] The Discord command %s failed',
                ctx.command,
                exc_info=error
            )
        await ctx.send('[error] The command failed. See the log of the bot.')
