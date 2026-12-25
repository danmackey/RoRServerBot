"""Declares chat commands on their handlers and looks them up by name."""

from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

from .enums import AuthStatus
from .user import User

if TYPE_CHECKING:
    from .ror_client import RoRClient

type CommandHandler = Callable[[Any, CommandContext], Awaitable[None]]
"""A method that runs a command. The first argument is its instance."""

_SPEC_ATTRIBUTE = '__command_spec__'


class CommandError(Exception):
    """Raised when a command fails for a reason that the player should know.

    The message is sent to the player, so start it with fixed text, never
    with text from a player.
    """


class InvalidArgumentsError(Exception):
    """Raised by a handler to answer with the usage of the command. A
    `ValueError` does the same."""


@dataclass(frozen=True)
class CommandContext:
    """One call of a command by a player."""

    client: 'RoRClient'
    user: User
    """The player who called the command."""
    name: str
    """The name or alias that the player used, in lowercase."""
    args: list[str]
    """The arguments as the player typed them."""

    async def reply(self, message: str) -> None:
        """Send a reply to the command, in as many chat messages as it
        needs.

        :param message: The reply. It must not start with text from a
        player.
        """
        await self.client.send_chat_lines(message)


@dataclass(frozen=True, kw_only=True)
class CommandSpec:
    """What a command is called, who can run it, and how."""

    name: str
    handler: CommandHandler
    """The function from the class body, so it isn't bound to an instance."""
    description: str
    usage: str = ''
    """The arguments only, without the prefix and the command name."""
    aliases: tuple[str, ...] = ()
    requires: AuthStatus = AuthStatus.NONE
    """The caller needs at least one of these flags. `NONE` lets everyone
    run the command, so check for it before calling `AuthStatus.has_any`."""
    min_args: int = 0
    max_args: int | None = 0
    """The most arguments allowed, or `None` for no limit."""
    cooldown: float | None = None
    """Seconds before the same player can run any command again after this
    one, or `None` for the default."""
    hidden: bool = False
    """Whether `help` leaves the command out, as if it didn't exist."""

    def __post_init__(self) -> None:
        for name in self.names:
            # Chat lines are split on whitespace, so nobody could call it.
            if name.split() != [name]:
                raise ValueError(f'Command name {name!r} must be one word')

        if self.min_args < 0:
            raise ValueError(f'{self.name}: min_args must not be negative')

        if self.max_args is not None and self.max_args < self.min_args:
            raise ValueError(
                f'{self.name}: max_args must not be less than min_args'
            )

        if self.cooldown is not None and self.cooldown < 0:
            raise ValueError(f'{self.name}: cooldown must not be negative')

    @property
    def names(self) -> tuple[str, ...]:
        """The name, followed by the aliases."""
        return (self.name, *self.aliases)


def command[THandler: CommandHandler](
    name: str,
    *,
    description: str,
    usage: str = '',
    aliases: tuple[str, ...] = (),
    requires: AuthStatus = AuthStatus.NONE,
    min_args: int = 0,
    max_args: int | None = 0,
    cooldown: float | None = None,
    hidden: bool = False,
) -> Callable[[THandler], THandler]:
    """Declare a method as the handler of a chat command.

    The parameters are the fields of `CommandSpec`. The method itself isn't
    changed. A `CommandRegistry` of its class finds the command. Put this
    decorator above any others, so that the command runs them too.

    :raises ValueError: If the names or limits aren't valid, or the method
    is called `_`.
    :raises TypeError: If the method already handles a command.
    """
    def decorator(func: THandler) -> THandler:
        if hasattr(func, _SPEC_ATTRIBUTE):
            raise TypeError(
                f'{func!r} already handles a command. Use aliases to give a '
                'command several names'
            )

        # A second `_` in the class would replace the first one, and neither
        # ruff nor mypy reports that for this name.
        if getattr(func, '__name__', None) == '_':
            raise ValueError(f'The handler of {name!r} needs its own name')

        spec = CommandSpec(
            name=name,
            handler=func,
            description=description,
            usage=usage,
            aliases=aliases,
            requires=requires,
            min_args=min_args,
            max_args=max_args,
            cooldown=cooldown,
            hidden=hidden,
        )
        setattr(func, _SPEC_ATTRIBUTE, spec)
        return func

    return decorator


class CommandRegistry:
    """The commands of a class, by name and alias."""

    def __init__(self, owner: type) -> None:
        """Collect the commands that a class declares or inherits.

        Create the registry at module level, below the class, so that a
        duplicate name fails the import. A subclass that overrides a
        handler has to declare it again with `@command`, or the command is
        left out.

        :param owner: The class with the `@command` methods.
        :raises ValueError: If two commands share a name or an alias.
        :raises TypeError: If another decorator is above `@command`.
        """
        self._specs: list[CommandSpec] = []
        self._by_name: dict[str, CommandSpec] = {}

        # Base classes go first, so that a subclass can override a method.
        attributes: dict[str, Any] = {}
        for cls in reversed(owner.__mro__):
            attributes.update(vars(cls))

        for attribute in attributes.values():
            spec = getattr(attribute, _SPEC_ATTRIBUTE, None)
            if not isinstance(spec, CommandSpec):
                continue
            # `functools.wraps` copies the spec, but not the handler in it.
            if spec.handler is not attribute:
                raise TypeError(
                    f'{spec.handler!r} has a decorator above `@command`'
                )
            self._add(spec)

    def _add(self, spec: CommandSpec) -> None:
        for name in map(str.lower, spec.names):
            if name in self._by_name:
                raise ValueError(
                    f'Command name {name!r} of {spec.handler!r} is already '
                    f'used by {self._by_name[name].handler!r}'
                )
            self._by_name[name] = spec

        self._specs.append(spec)

    def __iter__(self) -> Iterator[CommandSpec]:
        """Iterate over the commands in the order of their declaration.
        Each command comes once, whatever its number of aliases."""
        return iter(self._specs)

    def get(self, name: str) -> CommandSpec | None:
        """Look up a command by its name or an alias, ignoring case.

        :param name: The name to look up, without the prefix.
        :return: The command, or `None` if there is no such command.
        """
        return self._by_name.get(name.lower())
