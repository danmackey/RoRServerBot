"""Runs the chat commands that players send."""

import asyncio
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .commands import (
    CommandContext,
    CommandError,
    CommandRegistry,
    CommandSpec,
    InvalidArgumentsError,
)
from .enums import AuthStatus
from .ror_connection import SERVER_UID
from .user import User
from .user_registry import UserNotFoundError

if TYPE_CHECKING:
    from .ror_client import RoRClient

logger = logging.getLogger(__name__)

REPLY_DELAY_SEC = 0.2
"""How long to wait before running a command, to give the impression that
the bot is typing the response."""

DEFAULT_COOLDOWN_SEC = 2.0
"""How long a player has to wait after a command that doesn't set its own
cooldown."""

COOLDOWN_EXEMPT = AuthStatus.MOD | AuthStatus.ADMIN


@dataclass
class _Cooldown:
    """The wait of one player, which covers all commands."""

    ends_at: float
    is_warned: bool = False
    """Whether the player was already told to slow down."""


def _is_allowed(user: User, spec: CommandSpec) -> bool:
    # `NONE` means everyone, but `has_any` is never true for it.
    return not spec.requires or user.auth_status.has_any(spec.requires)


def _accepts_count(spec: CommandSpec, count: int) -> bool:
    return (
        count >= spec.min_args
        and (spec.max_args is None or count <= spec.max_args)
    )


class CommandDispatcher:
    """Runs the commands that players send, and answers their errors. It's
    the only caller of command handlers."""

    def __init__(
        self,
        client: 'RoRClient',
        registry: CommandRegistry,
        prefix: str,
        clock: Callable[[], float] = time.monotonic
    ) -> None:
        """Create a dispatcher.

        :param client: The client that runs the commands and sends the
        replies.
        :param registry: The commands of the client's class.
        :param prefix: The text that a chat line has to start with to be a
        command.
        :param clock: Returns the time in seconds, for the cooldowns.
        """
        self._client = client
        self._registry = registry
        self._prefix = prefix
        self._clock = clock
        self._cooldowns: dict[int, _Cooldown] = {}

    async def dispatch(self, uid: int, message: str) -> None:
        """Run a chat line if it is a command, and ignore it if not. Each
        error is answered with one reply. During a cooldown, only the first
        command gets a reply.

        :param uid: The uid of the sender. The server and unknown users
        can't run commands.
        :param message: The chat line.
        """
        if uid == SERVER_UID or not message.startswith(self._prefix):
            return

        line = message.removeprefix(self._prefix)
        # A space after the prefix means that it isn't a command.
        name, *args = line.split() if line[:1].strip() else ['']

        spec = self._registry.get(name)
        if spec is None:
            logger.debug(
                '[CMD] Ignored uid=%d, not a command: %r',
                uid,
                message
            )
            return

        await asyncio.sleep(REPLY_DELAY_SEC)

        try:
            user = self._client.server.users[uid]
        except UserNotFoundError:
            logger.debug('[CMD] Ignored unknown uid=%d %r', uid, message)
            return

        try:
            await self._run(user, spec, name.lower(), args)
        except CommandError as exc:
            logger.info('[CMD] Refused uid=%d %r: %r', uid, message, exc)
            await self._client.send_error_reply(uid, str(exc))

    def forget_user(self, uid: int) -> None:
        """Drop what is stored about a player who left.

        :param uid: The uid of the player.
        """
        self._cooldowns.pop(uid, None)

    def forget_all_users(self) -> None:
        """Drop what is stored about every player, after the connection
        ended."""
        self._cooldowns.clear()

    def _start_cooldown(self, user: User, spec: CommandSpec) -> bool:
        """Start the cooldown of a command, unless the player still has to
        wait for an earlier one.

        :param user: The player who called the command.
        :param spec: The command.
        :return: Whether the command can run. If not, the player was already
        told to slow down.
        :raises CommandError: If the player has to wait and wasn't told yet.
        """
        if user.auth_status.has_any(COOLDOWN_EXEMPT):
            return True

        now = self._clock()
        cooldown = self._cooldowns.get(user.unique_id)

        if cooldown is None or now >= cooldown.ends_at:
            seconds = (
                DEFAULT_COOLDOWN_SEC if spec.cooldown is None
                else spec.cooldown
            )
            self._cooldowns[user.unique_id] = _Cooldown(now + seconds)
            return True

        if cooldown.is_warned:
            return False

        cooldown.is_warned = True
        raise CommandError(
            'Slow down! Seconds until your next command: '
            f'{math.ceil(cooldown.ends_at - now)}'
        )

    async def _run(
        self,
        user: User,
        spec: CommandSpec,
        name: str,
        args: list[str]
    ) -> None:
        """Check a command and call its handler.

        :param user: The player who called the command.
        :param spec: The command.
        :param name: The name or alias that the player used, in lowercase.
        :param args: The arguments.
        :raises CommandError: With the reply for the player, if the command
        fails for any reason.
        """
        logger.info('[CMD] uid=%d cmd=%r args=%s', user.unique_id, name, args)

        # Failed calls count too, because they also get a reply.
        if not self._start_cooldown(user, spec):
            logger.debug('[CMD] Ignored uid=%d, cooldown', user.unique_id)
            return

        if not _is_allowed(user, spec):
            raise CommandError('You do not have permission to do that')

        if not _accepts_count(spec, len(args)):
            raise CommandError(self._get_usage(spec, name))

        ctx = CommandContext(
            client=self._client,
            user=user,
            name=name,
            args=args,
        )
        try:
            await spec.handler(self._client, ctx)
        except CommandError:
            raise
        except (InvalidArgumentsError, ValueError) as exc:
            logger.info('[CMD] Invalid arguments: %r', exc)
            raise CommandError(self._get_usage(spec, name)) from exc
        except Exception as exc:
            logger.exception('[CMD] Error in cmd=%r args=%s', name, args)
            raise CommandError(
                f'Something went wrong with {self._prefix}{name}'
            ) from exc

    def _get_usage(self, spec: CommandSpec, name: str) -> str:
        return f'Usage: {self._prefix}{name} {spec.usage}'.rstrip()

    def get_help(self, user: User, name: str | None = None) -> str:
        """Get the text that explains the commands.

        :param user: The player who asks. The list has only the commands
        that this player can run. Hidden commands are treated as unknown.
        :param name: The name or alias of the command to explain, or `None`
        to list all of them.
        :raises CommandError: If there is no command with that name.
        """
        if name is None:
            names = [
                name
                for spec in self._registry
                if _is_allowed(user, spec) and not spec.hidden
                for name in spec.names
            ]
            return (
                f'Available commands: {', '.join(names)}\n'
                f'Use {self._prefix}help <command> for more info'
            )

        spec = self._registry.get(name)
        if spec is None or spec.hidden:
            raise CommandError(f'Invalid command: {name}')

        return f'{spec.description}\n{self._get_usage(spec, name.lower())}'
