from dataclasses import FrozenInstanceError

import pytest

from ror_server_bot.ror_bot.models import Vector3


def test_distance() -> None:
    origin = Vector3()
    assert origin.distance(Vector3(x=2, y=3, z=6)) == 7


@pytest.mark.parametrize('name', ['x', 'y', 'z'])
def test_immutable(name: str) -> None:
    position = Vector3(x=1.0, y=2.0, z=3.0)
    with pytest.raises(FrozenInstanceError):
        setattr(position, name, 1.5)
    assert position == Vector3(x=1.0, y=2.0, z=3.0)


def test_equal_vectors_hash_the_same() -> None:
    position = Vector3(x=1.0, y=2.0, z=3.0)
    assert len({position, Vector3(x=1.0, y=2.0, z=3.0), Vector3()}) == 2


def test_unpacking() -> None:
    assert [*Vector3(x=1.0, y=2.0, z=3.0)] == [1.0, 2.0, 3.0]


def test_text() -> None:
    position = Vector3(x=1.0, y=-2.256, z=512.125)
    assert str(position) == f'{position}' == '(1.0, -2.256, 512.125)'
    assert f'{position:.2f}' == '(1.00, -2.26, 512.12)'
