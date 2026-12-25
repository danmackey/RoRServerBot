import logging
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from ror_server_bot.ror_bot.enums import ActorType
from ror_server_bot.ror_bot.models import load_truck_names, TruckFile

GUID = 'be428a3bdabde161a973cacf0b05f8db19db7348'
TRUCK_NAMES = {'agorao.truck': 'Bus RVI Agora orange'}


@pytest.fixture
def _fresh_truck_names() -> Iterator[None]:
    load_truck_names.cache_clear()
    yield
    load_truck_names.cache_clear()


@pytest.mark.usefixtures('_fresh_truck_names')
def test_truck_names_are_read_once() -> None:
    with patch.object(
        Path,
        'read_bytes',
        autospec=True,
        side_effect=Path.read_bytes
    ) as read_bytes:
        names = [
            TruckFile.from_filename(load_truck_names(), filename).name
            for filename in ('agorao.truck', 'log1.load', 'unlisted.truck')
        ]
    assert names == ['Bus RVI Agora orange', 'Log (47T)', 'unlisted']
    read_bytes.assert_called_once()


@pytest.mark.parametrize('filename', [
    'gravediggerftrws.truck',
    'GraveDiggerFTRWS.truck',
    'GRAVEDIGGERFTRWS.TRUCK',
])
def test_listed_filename_with_capitals_matches_any_case(filename: str) -> None:
    truck_file = TruckFile.from_filename(load_truck_names(), filename)
    assert truck_file.name == 'Gravedigger w/Flextire + Aux RWS'


@pytest.mark.usefixtures('_fresh_truck_names')
def test_first_of_filenames_that_differ_only_in_case_is_kept(
    caplog: pytest.LogCaptureFixture
) -> None:
    content = b'{"Bus.truck": "First", "bus.TRUCK": "Second"}'
    with patch.object(Path, 'read_bytes', return_value=content):
        assert load_truck_names() == {'bus.truck': 'First'}
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "'bus.TRUCK'" in record.getMessage()


@pytest.mark.usefixtures('_fresh_truck_names')
def test_shipped_filenames_differ_in_more_than_case(
    caplog: pytest.LogCaptureFixture
) -> None:
    assert load_truck_names()
    assert not caplog.records


@pytest.mark.parametrize(('stream_name', 'name', 'actor_type', 'bundle'), [
    ('agorao.truck', 'Bus RVI Agora orange', ActorType.TRUCK, None),
    ('agorao.TRUCK', 'Bus RVI Agora orange', ActorType.TRUCK, None),
    ('AGORAO.truck', 'Bus RVI Agora orange', ActorType.TRUCK, None),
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


def test_from_filename_keeps_the_case_of_the_stream_name() -> None:
    truck_file = TruckFile.from_filename(TRUCK_NAMES, 'Foo.zip:AGORAO.Truck')
    # Paths ignore case on Windows, so compare the text.
    assert str(truck_file.filename) == 'AGORAO.Truck'
    assert truck_file.bundle == 'Foo.zip'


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
