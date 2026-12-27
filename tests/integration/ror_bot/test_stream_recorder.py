import logging
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from ror_server_bot.log import log_client
from ror_server_bot.log.logger import ClientFilter
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    AuthStatus,
    MessageType,
    StreamType,
)
from ror_server_bot.ror_bot.models import ActorStreamData, ActorStreamRegister
from ror_server_bot.ror_bot.stream_recorder import Recording
from ror_server_bot.ror_bot.user import MAX_STREAMS_PER_USER
from tests.integration.fake_server import connected, FakeRoRServer, Frame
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


async def test_ended_playbacks_do_not_count_towards_the_stream_limit(
    server: FakeRoRServer,
    tmp_path: Path
) -> None:
    make_recording().save(tmp_path)
    client = make_client(server, tmp_path)
    recorder = client.stream_recorder

    async with connected(client):
        bot = client.server.users[client.server.unique_id]
        own_sids = bot.stream_ids
        for _ in range(MAX_STREAMS_PER_USER + 1):
            playback = await recorder.play_recording('truck')
            assert bot.stream_ids == [*own_sids, playback.stream_id]
            await recorder.stop_playback()

            frame = await server.receive(MessageType.STREAM_UNREGISTER)
            assert frame.stream_id == playback.stream_id
            assert bot.stream_ids == own_sids


@pytest.mark.parametrize('is_command', [True, False])
async def test_saving_does_not_delay_the_heartbeat(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_command: bool
) -> None:
    saving = threading.Event()
    has_heartbeats = threading.Event()
    save = Recording.save

    def wait_and_save(recording: Recording, folder: Path) -> None:
        saving.set()
        # The event loop has to go on for the heartbeats to arrive.
        assert has_heartbeats.wait(5), 'The save held up the heartbeat'
        save(recording, folder)

    monkeypatch.setattr(Recording, 'save', wait_and_save)
    source = make_recording()
    frame = ActorStreamData.from_bytes(
        bytes(ActorStreamData.calc_size() + 2000)
    )
    client = make_client(server, tmp_path)
    client.server._heartbeat_interval = 0.05
    player = make_player(auth=AuthStatus.MOD)

    async with connected(client):
        await server.send(Frame(MessageType.USER_INFO, player.pack(), 8))
        await server.send(
            Frame(MessageType.STREAM_REGISTER, source.stream.pack(), 8, 12)
        )
        await server.send(Frame(MessageType.CHAT, b'>record start 12 lap', 8))
        await server.receive(MessageType.CHAT)
        # 10 minutes, with the 10 frames a second that the game sends at most
        client.stream_recorder.recordings[8, 12].recording.frames.extend(
            frame.model_copy(update={'time': index * 100})
            for index in range(6_000)
        )

        if is_command:
            await server.send(Frame(MessageType.CHAT, b'>record stop 12', 8))
        else:
            await server.send(Frame(MessageType.USER_LEAVE, b'bye', 8))
        while not saving.is_set():
            await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        for _ in range(3):
            await server.receive(MessageType.STREAM_DATA_DISCARDABLE)
        assert server._received[MessageType.CHAT].empty()

        has_heartbeats.set()
        reply = await server.receive(MessageType.CHAT)
        assert reply.payload.endswith(b'saved as lap.rec')

    monkeypatch.undo()
    assert len(Recording.load(tmp_path, 'lap').frames) == 6_000


async def test_client_waits_for_its_files_when_it_disconnects(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path
) -> None:
    save = Recording.save

    def save_slowly(recording: Recording, folder: Path) -> None:
        time.sleep(0.2)
        save(recording, folder)

    monkeypatch.setattr(Recording, 'save', save_slowly)
    source = make_recording()
    client = make_client(server, tmp_path)
    recorder = client.stream_recorder
    client_filter = ClientFilter()
    caplog.handler.addFilter(client_filter)

    with caplog.at_level(logging.INFO), log_client('test'):
        async with connected(client):
            client.server.users.update(source.user)
            client.server.users[8].add_stream(source.stream)
            recorder.start_recording(8, 12, 'lap')
            recorder.recordings[8, 12].recording.frames += source.frames
        assert (tmp_path / 'lap.rec').is_file()
    caplog.handler.removeFilter(client_filter)

    # The thread that saves it keeps the client of the log lines.
    (record,) = (
        record for record in caplog.records
        if record.message.startswith('[REC] Saving')
    )
    assert record.__dict__['client'] == 'test'
