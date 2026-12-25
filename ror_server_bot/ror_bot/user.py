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


class StreamNotFoundError(Exception):
    """Raised when a stream is not found."""


@dataclass
class Stream:
    """A stream of a user: what the user registered, and the state that the
    bot keeps for it."""

    register: StreamRegister
    """The registration, as it is on the wire."""
    position: Vector3 | None = None
    """The position in meters, or None if the stream can't have one."""
    rotation: float | None = None
    """The rotation in radians, or None if the stream can't have one."""
    actor_type: ActorType | None = None
    """The type of the actor (parsed from the actor filename)."""

    @classmethod
    def from_register(cls, register: StreamRegister) -> Self:
        """Creates a stream that hasn't moved yet. Only characters and
        actors have a position and a rotation.

        :param register: The registration of the stream.
        :return: The stream.
        """
        if register.type is StreamType.ACTOR:
            truck_file = TruckFile.from_filename(
                load_truck_names(),
                register.name
            )
            return cls(register, Vector3(), 0.0, truck_file.type)
        if register.type is StreamType.CHARACTER:
            return cls(register, Vector3(), 0.0)
        return cls(register)


class CurrentStream(BaseModel):
    """The current stream of the user. This could be a character or an
    actor. The unique_id is the user associated with the stream. If the
    unique_id does not match the user's unique_id, then the user is in
    another user's vehicle."""

    unique_id: int = -1
    stream_id: int = -1


class User(BaseModel):
    info: UserInfo

    character_stream_id: int = -1
    chat_stream_id: int = -1
    stats: UserStats = Field(default_factory=UserStats)
    current_stream: CurrentStream = CurrentStream()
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
        """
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

    def get_stream(self, stream_id: int) -> Stream:
        """Gets a stream from the user.

        :param stream_id: The stream id of the stream to get.
        :return: The stream.
        """
        try:
            return self.streams[stream_id]
        except KeyError as e:
            raise StreamNotFoundError(stream_id) from e

    def get_current_stream(self) -> Stream:
        """Gets the current stream of the user.

        :return: The current stream of the user.
        """
        return self.streams[self.current_stream.stream_id]

    def set_current_stream(self, unique_id: int, stream_id: int) -> None:
        """Sets the current stream of the user.

        :param unique_id: The id of the user this stream belongs to.
        :param stream_id: The id of the stream.
        """
        self.current_stream.unique_id = unique_id
        self.current_stream.stream_id = stream_id

    def set_position(self, sid: int, position: Vector3) -> None:
        """Sets the position of the user.

        :param sid: The sid of the stream.
        :param position: The position of the user.
        """
        stream = self.streams[sid]

        if stream.position is None:
            return

        distance_meters = position.distance(stream.position)

        stream.position = position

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

    def get_position(self, sid: int | None = None) -> Vector3 | None:
        """Gets the position of a stream.

        :param sid: The sid of the stream, defaults to the current stream.
        :return: The position in meters, or None if the stream can't have
        one.
        :raises StreamNotFoundError: If the user has no stream `sid`.
        """
        if sid is None:
            stream = self.get_current_stream()
        else:
            stream = self.get_stream(sid)

        return stream.position

    def set_rotation(self, sid: int, rotation: float) -> None:
        """Sets the rotation of the user.

        :param sid: The sid of the stream.
        :param rotation: The rotation of the user in radians.
        """
        stream = self.streams[sid]

        if stream.rotation is None:
            return

        stream.rotation = rotation

    def get_rotation(self, sid: int | None = None) -> float | None:
        """Gets the rotation of a stream.

        :param sid: The sid of the stream, defaults to the current stream.
        :return: The rotation in radians, or None if the stream can't have
        one.
        :raises StreamNotFoundError: If the user has no stream `sid`.
        """
        if sid is None:
            stream = self.get_current_stream()
        else:
            stream = self.get_stream(sid)

        return stream.rotation
