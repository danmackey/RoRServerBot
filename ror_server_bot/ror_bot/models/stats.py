from datetime import datetime, timedelta
from typing import Self

from pydantic import BaseModel, Field


class DistanceStats(BaseModel):
    meters_driven: float = 0
    meters_sailed: float = 0
    meters_walked: float = 0
    meters_flown: float = 0

    def __iadd__(self, other: 'DistanceStats') -> Self:
        """Adds the distances of other statistics to these."""
        self.meters_driven += other.meters_driven
        self.meters_sailed += other.meters_sailed
        self.meters_walked += other.meters_walked
        self.meters_flown += other.meters_flown
        return self


class GlobalStats(DistanceStats):
    connected_at: datetime = Field(default_factory=datetime.now)
    usernames: set[str] = Field(default=set())
    user_count: int = 0
    connection_times: list[timedelta] = Field(default=[])

    def add_user(self, username: str) -> None:
        self.usernames.add(username)
        self.user_count += 1


class UserStats(DistanceStats):
    online_since: datetime = Field(default_factory=datetime.now)
