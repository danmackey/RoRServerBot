"""The events that a `RoRConnection` emits. Each one is a single object, so
mypy can check the parameter of a listener."""

from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, ClassVar

from .enums import RoRClientEvent
from .models import StreamData, StreamRegister, UserInfo
from .user import User

type ListenerResult = Coroutine[Any, Any, None] | None
"""What a listener returns. The connection runs a coroutine as a task."""


@dataclass(frozen=True)
class Event:
    """The base class of the events. To listen for an event, pass its class
    to `RoRConnection.on`."""

    type: ClassVar[RoRClientEvent]
    """The name of the event in the emitter and in the log."""


@dataclass(frozen=True)
class FrameStepEvent(Event):
    """Time passed. This is emitted at a stable rate."""

    type = RoRClientEvent.FRAME_STEP

    delta: float
    """The time since the last frame step, in seconds."""


@dataclass(frozen=True)
class NetQualityEvent(Event):
    """The quality of the bot's connection changed."""

    type = RoRClientEvent.NET_QUALITY

    net_quality: int


@dataclass(frozen=True)
class ChatEvent(Event):
    """A public chat message arrived."""

    type = RoRClientEvent.CHAT

    uid: int
    """The sender. `SERVER_UID` isn't a user, so don't look it up as one."""
    message: str


@dataclass(frozen=True)
class PrivateChatEvent(Event):
    """A private chat message to the bot arrived."""

    type = RoRClientEvent.PRIVATE_CHAT

    uid: int
    """The sender. `SERVER_UID` isn't a user, so don't look it up as one."""
    message: str


@dataclass(frozen=True)
class UserJoinEvent(Event):
    """A user joined the server."""

    type = RoRClientEvent.USER_JOIN

    uid: int
    user_info: UserInfo


@dataclass(frozen=True)
class UserInfoEvent(Event):
    """The server sent the details of a user. It does this for each user who
    is already there when the bot joins."""

    type = RoRClientEvent.USER_INFO

    uid: int
    user_info: UserInfo


@dataclass(frozen=True)
class UserLeaveEvent(Event):
    """A user left the server."""

    type = RoRClientEvent.USER_LEAVE

    uid: int
    user: User
    """The user as last known. The connection has already removed it."""


@dataclass(frozen=True)
class GameCmdEvent(Event):
    """A script command arrived."""

    type = RoRClientEvent.GAME_CMD

    uid: int
    """The sender. `SERVER_UID` isn't a user, so don't look it up as one."""
    command: str


@dataclass(frozen=True)
class StreamRegisterEvent(Event):
    """A user registered a stream, such as a vehicle."""

    type = RoRClientEvent.STREAM_REGISTER

    uid: int
    stream: StreamRegister


@dataclass(frozen=True)
class StreamRegisterResultEvent(Event):
    """A user answered the registration of a stream."""

    type = RoRClientEvent.STREAM_REGISTER_RESULT

    uid: int
    """The user who answered, not the owner of the stream."""
    stream: StreamRegister
    """The registration that the user sent back, with their status."""


@dataclass(frozen=True)
class StreamDataEvent(Event):
    """A user sent data for a stream."""

    type = RoRClientEvent.STREAM_DATA

    uid: int
    stream: StreamRegister
    data: StreamData | None
    """The data, or None if the bot doesn't read it, as for chat and AI
    streams."""


@dataclass(frozen=True)
class StreamUnregisterEvent(Event):
    """A user removed a stream."""

    type = RoRClientEvent.STREAM_UNREGISTER

    uid: int
    stream_id: int
    """The stream. The connection has already removed it."""
