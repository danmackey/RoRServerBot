import math
from collections.abc import Iterator
from dataclasses import dataclass


# Recordings store this as an object with the field names as keys.
@dataclass(frozen=True, slots=True)
class Vector3:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0

    def __iter__(self) -> Iterator[float]:
        return iter((self.x, self.y, self.z))

    def __str__(self) -> str:
        return f'({self.x}, {self.y}, {self.z})'

    def __format__(self, format_spec: str) -> str:
        return (
            f'({self.x:{format_spec}}, '
            f'{self.y:{format_spec}}, '
            f'{self.z:{format_spec}})'
        )

    def distance(self, other: 'Vector3') -> float:
        """Calculates the distance to another Vector3

        :param other: A Vector3 to calculate the distance to
        :return: The distance to the other Vector3
        """
        return math.dist((*self,), (*other,))
