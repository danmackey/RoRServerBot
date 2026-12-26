from dataclasses import dataclass
from typing import Self

from pydantic import BaseModel, Field

from .enums import ActorType, AuthStatus, Color, StreamType
from .models import (
    load_truck_names,
    StreamRegister,
    TruckFile,
    UserInfo,
    UserStats,
    Vector3,
)

MAX_STREAMS_PER_USER = 20 + 2 + 10
"""The most streams that one user can have: ror-server's default vehicle
limit, its non-vehicle streams (chat and character), and a margin."""


class StreamNotFoundError(Exception):
    """Raised when a stream is not found."""


class TooManyStreamsError(ValueError):
    """Raised when a user can't have another stream."""


@dataclass
class Stream:
    """A stream of a user: what the user registered, and the state that the
    bot keeps for it."""

    register: StreamRegister
    """The registration, as it is on the wire."""
    position: Vector3 | None = None
    """The position in meters, or None if the stream hasn't sent one or
    can't have one."""
    rotation: float | None = None
    """The rotation in radians, or None if the stream hasn't sent one or
    can't have one. The data of actors has no rotation."""
    actor_type: ActorType | None = None
    """The type of the actor (parsed from the actor filename)."""

    @classmethod
    def from_register(cls, register: StreamRegister) -> Self:
        """Creates a stream that hasn't sent any data yet.

        :param register: The registration of the stream.
        :return: The stream.
        """
        if register.type is StreamType.ACTOR:
            truck_file = TruckFile.from_filename(
                load_truck_names(),
                register.name
            )
            return cls(register, actor_type=truck_file.type)
        return cls(register)


class CurrentStream(BaseModel):
    """The current stream of the user. This could be a character or an
    actor. The unique_id is the user associated with the stream. If the
    unique_id does not match the user's unique_id, then the user is in
    another user's vehicle."""

    unique_id: int
    stream_id: int


class User(BaseModel):
    """A user on the server, with their streams and statistics."""

    info: UserInfo

    character_stream_id: int = -1
    chat_stream_id: int = -1
    stats: UserStats = Field(default_factory=UserStats)
    current_stream: CurrentStream | None = None
    """The stream that the user is using, or None while that isn't known. It
    can be gone already, so use `UserRegistry.get_current_stream` to get the
    `Stream`."""
    streams: dict[int, Stream] = Field(default={})
    """Streams registered to the user."""

    @property
    def unique_id(self) -> int:
        """Get the unique id of the user."""
        return self.info.unique_id

    @property
    def auth_status(self) -> AuthStatus:
        """Get the authentication status of the user."""
        return self.info.auth_status

    @property
    def username(self) -> str:
        """Get the username of the user."""
        return self.info.username

    @property
    def username_colored(self) -> str:
        """Get the username formatted with the user's color."""
        return (
            f'{self.info.user_color}{self.info.username}{Color.WHITE.value}'
        )

    @property
    def language(self) -> str:
        """Get the language of the user."""
        return self.info.language

    @property
    def client_name(self) -> str:
        """Get the client name of the user."""
        return self.info.client_name

    @property
    def client_version(self) -> str:
        """Get the client version of the user."""
        return self.info.client_version

    @property
    def client_guid(self) -> str:
        """Get the client guid of the user."""
        return self.info.client_guid

    @property
    def total_streams(self) -> int:
        """Get the total number of streams the user has."""
        return len(self.streams)

    @property
    def stream_ids(self) -> list[int]:
        """Get the ids of the streams the user has."""
        return list(self.streams.keys())

    def add_stream(self, register: StreamRegister) -> Stream:
        """Adds a stream to the user.

        :param register: The registration of the stream to add.
        :return: The added stream.
        :raises TooManyStreamsError: If the stream is new and the user
        already has `MAX_STREAMS_PER_USER` streams.
        """
        if (
            register.origin_stream_id not in self.streams
            and self.total_streams >= MAX_STREAMS_PER_USER
        ):
            raise TooManyStreamsError(
                f'User has too many streams: {self.total_streams}'
            )

        stream = Stream.from_register(register)
        if register.type is StreamType.CHARACTER:
            self.character_stream_id = register.origin_stream_id
        elif register.type is StreamType.CHAT:
            self.chat_stream_id = register.origin_stream_id
        self.streams[register.origin_stream_id] = stream
        return stream

    def delete_stream(self, stream_id: int) -> None:
        """Deletes a stream from the user.

        :param stream_id: The stream id of the stream to delete.
        :raises StreamNotFoundError: If the user has no such stream.
        """
        register = self.get_stream(stream_id).register
        del self.streams[stream_id]

        if register.origin_stream_id == self.character_stream_id:
            self.character_stream_id = -1
        elif register.origin_stream_id == self.chat_stream_id:
            self.chat_stream_id = -1

        if self.current_stream == CurrentStream(
            unique_id=self.unique_id,
            stream_id=stream_id
        ):
            self.current_stream = None

    def get_stream(self, stream_id: int) -> Stream:
        """Gets a stream from the user.

        :param stream_id: The stream id of the stream to get.
        :return: The stream.
        """
        try:
            return self.streams[stream_id]
        except KeyError as e:
            raise StreamNotFoundError(stream_id) from e

    def set_current_stream(self, unique_id: int, stream_id: int) -> None:
        """Sets the current stream of the user.

        :param unique_id: The id of the user this stream belongs to.
        :param stream_id: The id of the stream.
        """
        self.current_stream = CurrentStream(
            unique_id=unique_id,
            stream_id=stream_id
        )

    def set_position(self, sid: int, position: Vector3) -> None:
        """Sets the position of a stream, and counts the distance from its
        previous position. Only characters and actors have a position.

        :param sid: The sid of the stream.
        :param position: The position of the stream, in meters.
        """
        stream = self.streams[sid]

        if stream.register.type not in (
            StreamType.CHARACTER,
            StreamType.ACTOR
        ):
            return

        previous_position = stream.position
        stream.position = position

        # The first position isn't a move.
        if previous_position is None:
            return

        distance_meters = position.distance(previous_position)

        if stream.register.type is StreamType.CHARACTER:
            self.stats.meters_walked += distance_meters
        elif stream.register.type is StreamType.ACTOR:
            if stream.actor_type in (
                ActorType.CAR,
                ActorType.TRUCK,
                ActorType.TRAIN
            ):
                self.stats.meters_driven += distance_meters
            elif stream.actor_type is ActorType.BOAT:
                self.stats.meters_sailed += distance_meters
            elif stream.actor_type is ActorType.AIRPLANE:
                self.stats.meters_flown += distance_meters

    def get_position(self, sid: int) -> Vector3 | None:
        """Gets the position of a stream.

        :param sid: The sid of the stream.
        :return: The position in meters, or None if the stream hasn't sent
        one or can't have one.
        :raises StreamNotFoundError: If the user has no stream `sid`.
        """
        return self.get_stream(sid).position

    def set_rotation(self, sid: int, rotation: float) -> None:
        """Sets the rotation of a stream. Only characters have a rotation.

        :param sid: The sid of the stream.
        :param rotation: The rotation of the stream, in radians.
        """
        stream = self.streams[sid]

        if stream.register.type is StreamType.CHARACTER:
            stream.rotation = rotation

    def get_rotation(self, sid: int) -> float | None:
        """Gets the rotation of a stream.

        :param sid: The sid of the stream.
        :return: The rotation in radians, or None if the stream hasn't sent
        one or can't have one.
        :raises StreamNotFoundError: If the user has no stream `sid`.
        """
        return self.get_stream(sid).rotation
