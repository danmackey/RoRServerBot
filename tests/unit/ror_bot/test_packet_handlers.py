"""How `@handles` methods are collected into a registry"""

import pytest

from ror_server_bot.ror_bot.enums import MessageType
from ror_server_bot.ror_bot.models import Packet
from ror_server_bot.ror_bot.packet_handlers import get_packet_handlers, handles
from ror_server_bot.ror_bot.ror_connection import RoRConnection


def test_handlers_are_found_by_type() -> None:
    class Owner:
        @handles(MessageType.CHAT, MessageType.PRIVATE_CHAT)
        async def _on_chat(self, packet: Packet) -> None: ...

        @handles(MessageType.HELLO)
        async def _on_hello(self, packet: Packet) -> None: ...

        async def other(self, packet: Packet) -> None: ...

    handlers = get_packet_handlers(Owner)

    assert handlers == {
        MessageType.CHAT: Owner._on_chat,
        MessageType.PRIVATE_CHAT: Owner._on_chat,
        MessageType.HELLO: Owner._on_hello,
    }
    # The type of a received packet is a plain number.
    assert handlers[1025] is Owner._on_hello


def test_duplicate_type_is_an_error() -> None:
    class Owner:
        @handles(MessageType.CHAT)
        async def first(self, packet: Packet) -> None: ...

        @handles(MessageType.CHAT)
        async def second(self, packet: Packet) -> None: ...

    with pytest.raises(ValueError, match=r'CHAT of .*second.*first'):
        get_packet_handlers(Owner)


def test_second_decorator_is_an_error() -> None:
    with pytest.raises(TypeError, match='already handles packets'):
        @handles(MessageType.CHAT)
        @handles(MessageType.PRIVATE_CHAT)
        async def on_chat(self: object, packet: Packet) -> None: ...


def test_only_unused_types_have_no_handler() -> None:
    """A handler that isn't found would only show in the log"""
    assert set(MessageType) - set(get_packet_handlers(RoRConnection)) == {
        MessageType.SERVER_VERSION,
        MessageType.SERVER_SETTINGS,
        MessageType.MASTER_SERVER_INFO,
        MessageType.STREAM_DATA_DISCARDABLE,
    }
