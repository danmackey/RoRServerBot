import pytest

from ror_server_bot.ror_bot.models import Vector3


def test_distance() -> None:
    origin = Vector3()
    assert origin.distance(Vector3(x=2, y=3, z=6)) == 7


def test_unhashable() -> None:
    with pytest.raises(TypeError, match='unhashable'):
        hash(Vector3())
