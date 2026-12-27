import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    MessageType,
    StreamType,
)
from ror_server_bot.ror_bot.models import ActorStreamData, ActorStreamRegister
from ror_server_bot.ror_bot.stream_recorder import Recording
from tests.integration.fake_server import connected, FakeRoRServer
from tests.integration.helpers import make_client, make_player


def make_recording() -> Recording:
    """Make a recording of a parked vehicle"""
    frame = ActorStreamData.from_bytes(bytes(ActorStreamData.calc_size()))
    return Recording(
        user=make_player(),
        stream=ActorStreamRegister(
            type=StreamType.ACTOR,
            status=ActorStreamStatus.UNKNOWN,
            origin_source_id=8,
            origin_stream_id=12,
            name='agorao.truck',
            buffer_size=0,
            timestamp=0,
            skin='',
            section_config='',
        ),
        frames=[
            frame.model_copy(update={'time': time_ms})
            for time_ms in (0, 50, 100, 150)
        ],
        filename=Path('truck.rec'),
    )


async def test_system_clock_does_not_disturb_a_playback(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path
) -> None:
    make_recording().save(tmp_path)
    client = make_client(server, tmp_path)
    now = time.time()
    sent_times: list[int] = []

    async with connected(client):
        playback = await client.stream_recorder.play_recording(
            'truck.rec',
            loop=True
        )

        for clock_change in 0, -3600, 3600:
            clock = Mock(return_value=now + clock_change)
            monkeypatch.setattr(time, 'time', clock)
            count = len(sent_times) + 4
            while len(sent_times) < count:
                # The bot's character sends the same type.
                frame = await server.receive(
                    MessageType.STREAM_DATA_DISCARDABLE
                )
                if frame.stream_id == playback.stream_id:
                    sent_times.append(
                        ActorStreamData.from_bytes(frame.payload).time
                    )

    assert sent_times == sorted(set(sent_times))
    assert sent_times[0] >= 0
    assert sent_times[-1] < 10_000


async def test_removes_vehicle_after_playing_once(
    server: FakeRoRServer,
    tmp_path: Path
) -> None:
    make_recording().save(tmp_path)
    client = make_client(server, tmp_path)

    async with connected(client):
        playback = await client.stream_recorder.play_recording('truck')

        frame = await server.receive(MessageType.STREAM_UNREGISTER)
        assert frame.stream_id == playback.stream_id
        assert client.stream_recorder.playlist == []

    sent = 0
    while not server._received[MessageType.STREAM_DATA_DISCARDABLE].empty():
        frame = await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        sent += frame.stream_id == playback.stream_id
    assert sent == len(playback.recording.frames)
