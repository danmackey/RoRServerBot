from importlib import resources
from pathlib import Path
from unittest.mock import Mock

import pytest

from ror_server_bot.ror_bot.enums import ActorType
from ror_server_bot.ror_bot.models import load_truck_names, TruckFile

GUID = 'be428a3bdabde161a973cacf0b05f8db19db7348'
TRUCK_NAMES = {'agorao.truck': 'Bus RVI Agora orange'}


def test_truck_names_are_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    files = Mock(wraps=resources.files)
    monkeypatch.setattr(resources, 'files', files)
    load_truck_names.cache_clear()

    names = [
        TruckFile.from_filename(load_truck_names(), filename).name
        for filename in ('agorao.truck', 'log1.load', 'unlisted.truck')
    ]
    assert names == ['Bus RVI Agora orange', 'Log (47T)', 'unlisted']
    files.assert_called_once_with('ror_server_bot')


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
    stream_name: str,
    name: str,
    actor_type: ActorType | None,
    bundle: str | None
) -> None:
    truck_file = TruckFile.from_filename(TRUCK_NAMES, stream_name)
    assert truck_file.name == name
    assert truck_file.type is actor_type
    assert truck_file.bundle == bundle


def test_from_filename_excludes_bundle_from_filename() -> None:
    truck_file = TruckFile.from_filename(TRUCK_NAMES, 'foo.zip:bar.truck')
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
    stream_name: str,
    guid: str | None
) -> None:
    assert TruckFile.from_filename(TRUCK_NAMES, stream_name).guid == guid
