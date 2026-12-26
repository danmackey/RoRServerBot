import logging
from collections.abc import Iterator, Mapping
from datetime import datetime

from ror_server_bot.logging import pformat

from .models import GlobalStats, UserInfo
from .user import Stream, StreamNotFoundError, User

logger = logging.getLogger(__name__)


class UserNotFoundError(KeyError):
    """Raised when a user is not found."""


class UserAlreadyExistsError(Exception):
    """Raised when a user already exists."""


class UserRegistry(Mapping[int, User]):
    """The users on the server by uid, including the bot, and the statistics
    of every player who joined. The server itself isn't a user."""

    def __init__(self) -> None:
        self._users: dict[int, User] = {}
        self._bot_uids: set[int] = set()
        """The users who are the bot. After a drop, the server can list the
        bot of the earlier connection too, until it notices."""
        self._last_bot_uid = 0
        self._cleared_players: set[tuple[int, str]] = set()
        """The uid and username of the players who can still be on the server
        when the bot returns."""
        self._cleared_bots: set[tuple[int, str]] = set()
        """The same for the bot of earlier connections."""
        self.stats = GlobalStats()
        """The statistics, without the bot. The distances and connection
        times don't include the players who are online."""

    def __getitem__(self, uid: int) -> User:
        """Gets a user.

        :param uid: The uid of the user.
        :return: The user.
        :raises UserNotFoundError: If there is no such user.
        """
        try:
            return self._users[uid]
        except KeyError as e:
            # Formatting every user takes a while.
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    '[USER] uid=%d not found in users %s',
                    uid,
                    pformat(self._users)
                )
            raise UserNotFoundError(f'User uid={uid} not found') from e

    def __iter__(self) -> Iterator[int]:
        return iter(self._users)

    def __len__(self) -> int:
        return len(self._users)

    def by_username(self, username: str) -> User | None:
        """Gets a user by their username. Usernames aren't unique.

        :param username: The username of the user.
        :return: The first user to join with that name, if any.
        """
        for user in self._users.values():
            if user.username == username:
                return user
        return None

    def get_current_stream(self, user: User) -> Stream:
        """Gets the stream that a user is using: their character, or the
        vehicle they are in, which can belong to another user.

        :param user: The user.
        :return: The current stream of the user.
        :raises StreamNotFoundError: If the current stream isn't known, or
        is gone or not registered yet.
        """
        current = user.current_stream
        if current is None:
            raise StreamNotFoundError(
                f'User uid={user.unique_id} has no current stream'
            )

        owner = self._users.get(current.unique_id)
        if owner is None:
            raise StreamNotFoundError(current)
        return owner.get_stream(current.stream_id)

    def add(self, user_info: UserInfo, *, is_bot: bool = False) -> None:
        """Adds a user, and counts them in the statistics. A player who was
        online at the last `clear` isn't counted again.

        :param user_info: The user info of the user to add.
        :param is_bot: Whether the user is this bot, which isn't counted.
        :raises UserAlreadyExistsError: If the uid is taken.
        """
        if user_info.unique_id in self._users:
            raise UserAlreadyExistsError(
                f'User uid={user_info.unique_id} already exists'
            )

        self._users[user_info.unique_id] = User(info=user_info)

        if is_bot:
            # Uids only go up, until the server restarts and everyone joins
            # again.
            if user_info.unique_id <= self._last_bot_uid:
                self._cleared_players.clear()
                self._cleared_bots.clear()
            self._last_bot_uid = user_info.unique_id

        key = (user_info.unique_id, user_info.username)
        if is_bot or key in self._cleared_bots:
            self._bot_uids.add(user_info.unique_id)
        elif key in self._cleared_players:
            self._cleared_players.remove(key)
        else:
            self.stats.add_user(user_info.username)

        logger.debug(
            '[USER] Added username=%r uid=%d %s',
            user_info.username,
            user_info.unique_id,
            user_info
        )

    def update(self, user_info: UserInfo) -> None:
        """Updates the user info of a user, or adds the user if they're new.

        :param user_info: The new user info.
        """
        if user_info.unique_id not in self._users:
            self.add(user_info)
        else:
            self._users[user_info.unique_id].info = user_info

        logger.debug(
            '[USER] Updated username=%r uid=%d %s',
            user_info.username,
            user_info.unique_id,
            user_info
        )

    def delete(self, uid: int) -> None:
        """Deletes a user, and adds a player's statistics to the total.

        :param uid: The uid of the user to delete.
        :raises UserNotFoundError: If there is no such user.
        """
        user = self[uid]
        del self._users[uid]
        if uid in self._bot_uids:
            self._bot_uids.remove(uid)
        else:
            self._add_to_total(user)

        logger.debug(
            '[USER] Deleted username=%r uid=%d %s',
            user.username,
            uid,
            user
        )

    def clear(self) -> None:
        """Forgets every user, and adds the players' statistics to the total.
        Call this when the connection ends, because their connection times
        end now."""
        # The bot can lose a connection before it hears of every player, so
        # keep the ones from before.
        for uid, user in self._users.items():
            if uid in self._bot_uids:
                self._cleared_bots.add((uid, user.username))
            else:
                self._cleared_players.add((uid, user.username))
                self._add_to_total(user)

        self._users.clear()
        self._bot_uids.clear()

    def _add_to_total(self, user: User) -> None:
        """Adds the statistics of a player who is gone to the total.

        :param user: The player.
        """
        self.stats += user.stats
        self.stats.connection_times.append(
            datetime.now() - user.stats.online_since
        )
