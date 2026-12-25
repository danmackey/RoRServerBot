from collections.abc import Awaitable, Callable
from typing import Any

from .enums import MessageType
from .models import Packet

type PacketHandler = Callable[[Any, Packet], Awaitable[None]]
"""A method that handles a packet. The first parameter is `self`."""

_TYPES_ATTRIBUTE = '__packet_types__'


def handles[THandler: PacketHandler](
    *message_types: MessageType
) -> Callable[[THandler], THandler]:
    """Declare a method as the handler of one or more message types.

    The method itself isn't changed. `get_packet_handlers` of its class
    finds it.

    :param message_types: The message types that the method handles.
    :raises TypeError: If the method already has a `@handles`.
    """
    def decorator(func: THandler) -> THandler:
        if hasattr(func, _TYPES_ATTRIBUTE):
            raise TypeError(
                f'{func!r} already handles packets. Give one `@handles` all '
                'of its types'
            )
        setattr(func, _TYPES_ATTRIBUTE, message_types)
        return func

    return decorator


def get_packet_handlers(owner: type) -> dict[int, PacketHandler]:
    """Collect the packet handlers that a class declares.

    Call this at module level, below the class, so that a duplicate type
    fails the import.

    :param owner: The class with the `@handles` methods.
    :return: The handler of each message type. The keys are plain numbers
    too, because `MessageType` is an `IntEnum`.
    :raises ValueError: If two methods handle the same type.
    """
    handlers: dict[int, PacketHandler] = {}
    for attribute in vars(owner).values():
        for message_type in getattr(attribute, _TYPES_ATTRIBUTE, ()):
            if message_type in handlers:
                raise ValueError(
                    f'{message_type.name} of {attribute!r} is already '
                    f'handled by {handlers[message_type]!r}'
                )
            handlers[message_type] = attribute
    return handlers
