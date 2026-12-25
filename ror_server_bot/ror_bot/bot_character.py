import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable

from .enums import CharacterAnimation, CharacterCommand
from .models import CharacterPositionStreamData, Vector3
from .user import Stream

logger = logging.getLogger(__name__)


class BotCharacter:
    """The bot's own character: where it stands, and the heartbeat that
    keeps the bot on the server."""

    def __init__(
        self,
        stream: Stream,
        send_stream_data: Callable[
            [int, CharacterPositionStreamData],
            Awaitable[None]
        ],
        *,
        position: Vector3,
        rotation: float
    ) -> None:
        """Places the bot, without sending anything yet.

        :param stream: The bot's character stream, which stores the position
        and rotation.
        :param send_stream_data: Sends the data of the stream with an id.
        :param position: The position to start at, in meters.
        :param rotation: The rotation to start with, in radians.
        """
        self._stream = stream
        self._send_stream_data = send_stream_data
        self._stream.position = position
        self._stream.rotation = rotation

    @property
    def position(self) -> Vector3:
        """The position of the bot, in meters."""
        if self._stream.position is None:
            raise ValueError('Position is None')
        return self._stream.position

    @property
    def rotation(self) -> float:
        """The rotation of the bot, in radians."""
        if self._stream.rotation is None:
            raise ValueError('Rotation is None')
        return self._stream.rotation

    async def move(self, position: Vector3) -> None:
        """Moves the bot to a new position.

        :param position: The position to move the bot to, in meters.
        :raises ValueError: If a coordinate isn't a finite 32-bit float.
        """
        await self._place(position, self.rotation)

    async def rotate(self, rotation: float) -> None:
        """Rotates the bot in place.

        :param rotation: The new rotation of the bot, in radians.
        :raises ValueError: If the rotation isn't a finite 32-bit float.
        """
        await self._place(self.position, rotation)

    async def heartbeat_loop(self, interval: float) -> None:
        """Sends the position on a constant interval, so that the server
        doesn't kick the bot for inactivity. The first one is sent after one
        interval.

        :param interval: The time between heartbeats, in seconds.
        """
        logger.info(
            'Sending character stream data every %f seconds.',
            interval
        )

        prev_time = time.monotonic()
        while True:
            await asyncio.sleep(interval)

            curr_time = time.monotonic()
            delta = curr_time - prev_time
            prev_time = curr_time

            await self._place(self.position, self.rotation, delta)

    async def _place(
        self,
        position: Vector3,
        rotation: float,
        animation_time: float = 0.0
    ) -> None:
        """Stores and sends the position and rotation of the bot.

        :param position: The position of the bot, in meters.
        :param rotation: The rotation of the bot, in radians.
        :param animation_time: How far to advance the animation, in seconds,
        defaults to 0.0.
        :raises ValueError: If a value isn't a finite 32-bit float. Nothing
        is stored or sent then.
        """
        if not all(map(math.isfinite, (*position, rotation))):
            raise ValueError(f'Not finite: {position}, {rotation}')

        stream_data = CharacterPositionStreamData(
            command=CharacterCommand.POSITION,
            position=position,
            rotation=rotation,
            animation_time=animation_time,
            animation_mode=CharacterAnimation.IDLE_SWAY,
        )

        # The heartbeat sends the stored values again, and one that can't be
        # packed would end the connection. So pack them before storing them.
        try:
            stream_data.pack()
        except OverflowError as exc:
            raise ValueError(f'Too large: {position}, {rotation}') from exc

        # `User.set_position` would count the distance as walked.
        self._stream.position = position
        self._stream.rotation = rotation

        await self._send_stream_data(
            self._stream.register.origin_stream_id,
            stream_data
        )
