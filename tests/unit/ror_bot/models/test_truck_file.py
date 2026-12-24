import json
from pathlib import Path

import pytest

from ror_server_bot.ror_bot.enums import ActorType
from ror_server_bot.ror_bot.models import TruckFile

GUID = 'be428a3bdabde161a973cacf0b05f8db19db7348'


@pytest.fixture
def truck_list(tmp_path: Path) -> Path:
    """A truck list that only names agorao.truck"""
    path = tmp_path / 'truck_to_name.json'
    path.write_text(json.dumps({'agorao.truck': 'Bus RVI Agora orange'}))
    return path


@pytest.mark.parametrize(('stream_name', 'name', 'actor_type', 'bundle'), [
    ('agorao.truck', 'Bus RVI Agora orange', ActorType.TRUCK, None),
    ('foo.zip:bar.truck', 'bar', ActorType.TRUCK, 'foo.zip'),
    ('semi-truck.truck', 'semi-truck', ActorType.TRUCK, None),
    ('Agora.TRUCK', 'Agora', ActorType.TRUCK, None),
    (f'{GUID}-peterbilt.truck', 'peterbilt', ActorType.TRUCK, None),
    ('thing.machine', 'thing', None, None),
    (
        'foo.zip:agorao.truck',
        'Bus RVI Agora orange',
        ActorType.TRUCK,
        'foo.zip',
    ),
    ('foo:bar:baz.load', 'bar:baz', ActorType.LOAD, 'foo'),
    (':bar.truck', 'bar', ActorType.TRUCK, None),
    ('b6b0UID-semi.truck', 'semi', ActorType.TRUCK, None),
    ('6810cUID-chevs10low.truck', 'chevs10low', ActorType.TRUCK, None),
    (f'{GUID}-b6b0UID-semi.truck', 'semi', ActorType.TRUCK, None),
    ('b6b0UID-.truck', 'b6b0UID-', ActorType.TRUCK, None),
    (
        'JeepWranglerUnlimited-(Stock).truck',
        'JeepWranglerUnlimited-(Stock)',
        ActorType.TRUCK,
        None,
    ),
    ('truck', 'truck', None, None),
])
def test_from_filename(
    truck_list: Path,
    stream_name: str,
    name: str,
    actor_type: ActorType | None,
    bundle: str | None
) -> None:
    truck_file = TruckFile.from_filename(truck_list, stream_name)
    assert truck_file.name == name
    assert truck_file.type is actor_type
    assert truck_file.bundle == bundle


def test_from_filename_excludes_bundle_from_filename(truck_list: Path) -> None:
    truck_file = TruckFile.from_filename(truck_list, 'foo.zip:bar.truck')
    assert truck_file.filename == Path('bar.truck')


@pytest.mark.parametrize(('stream_name', 'guid'), [
    (f'{GUID}-peterbilt.truck', GUID),
    (f'{GUID}_peterbilt.truck', GUID),
    (f'foo.zip:{GUID}-peterbilt.truck', GUID),
    ('agorao.truck', None),
    ('foo.zip:bar.truck', None),
    ('semi-truck.truck', None),
    ('Agora.TRUCK', None),
    ('thing.machine', None),
    ('JeepWranglerUnlimited-(Stock).truck', None),
    ('b6b0UID-semi.truck', None),
])
def test_from_filename_guid(
    truck_list: Path,
    stream_name: str,
    guid: str | None
) -> None:
    assert TruckFile.from_filename(truck_list, stream_name).guid == guid
