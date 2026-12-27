import asyncio
import contextlib
import errno
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ror_server_bot.log import log_client
from ror_server_bot.log.logger import ClientFilter
from ror_server_bot.ror_bot import (
    ClientSupervisor,
    dispatcher,
    supervisor,
    SupervisorState,
    SupervisorStateEvent,
    unreadable_packets,
)
from ror_server_bot.ror_bot.enums import (
    ActorStreamStatus,
    AuthStatus,
    MessageType,
    StreamType,
)
from ror_server_bot.ror_bot.events import (
    ChatEvent,
    FrameStepEvent,
    StreamDataEvent,
)
from ror_server_bot.ror_bot.models import ActorStreamData, ActorStreamRegister
from tests.integration.fake_server import FakeRoRServer, Frame
from tests.integration.helpers import (
    ask,
    get_errors,
    make_config,
    make_player,
    NO_RECORDINGS,
)

CONNECTING = SupervisorState.CONNECTING
CONNECTED = SupervisorState.CONNECTED
RECONNECTING = SupervisorState.RECONNECTING
STOPPED = SupervisorState.STOPPED

SID = 12

VEHICLE_REGISTER = Frame(
    MessageType.STREAM_REGISTER,
    ActorStreamRegister(
        type=StreamType.ACTOR,
        status=ActorStreamStatus.UNKNOWN,
        origin_source_id=8,
        origin_stream_id=SID,
        name='agorao.truck',
        buffer_size=0,
        timestamp=0,
        skin='',
        section_config='',
    ).pack(),
    8,
    SID
)
VEHICLE_DATA = Frame(
    MessageType.STREAM_DATA,
    bytes(ActorStreamData.calc_size()),
    8,
    SID
)


@pytest.fixture
async def other_server() -> AsyncIterator[FakeRoRServer]:
    """A second fake RoR server that accepts connections"""
    server = FakeRoRServer()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
def delays(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, bool]]:
    """The failures in a row, and whether the server was full, at each wait

    It also makes the supervisor try again without a wait.
    """
    calls: list[tuple[int, bool]] = []

    def get_no_delay(
        interval: float,
        failures: int,
        *,
        is_server_full: bool
    ) -> float:
        calls.append((failures, is_server_full))
        return 0

    monkeypatch.setattr(supervisor, 'get_retry_delay', get_no_delay)
    return calls


class Run:
    """A supervisor that runs in a task, and its state changes"""

    def __init__(
        self,
        server: FakeRoRServer,
        tries: int = 2,
        client_id: str = 'test',
        recordings_folder: Path = NO_RECORDINGS
    ) -> None:
        self.supervisor = ClientSupervisor(
            make_config(server, tries, client_id=client_id),
            recordings_folder
        )
        self.client = self.supervisor.client
        self.events: list[SupervisorStateEvent] = []
        self._changed = asyncio.Event()
        self.supervisor.on_state_change(self._on_state_change)
        self.task: asyncio.Task[None]

    def _on_state_change(self, event: SupervisorStateEvent) -> None:
        self.events.append(event)
        self._changed.set()

    @property
    def states(self) -> list[SupervisorState]:
        return [event.state for event in self.events]

    async def wait_for(self, state: SupervisorState, count: int = 1) -> None:
        """Wait until the supervisor was in a state a number of times"""
        async with asyncio.timeout(5):
            while self.states.count(state) < count:
                self._changed.clear()
                await self._changed.wait()

    async def wait_stopped(self) -> None:
        """Wait until the supervisor stops by itself"""
        async with asyncio.timeout(5):
            await self.task


@contextlib.asynccontextmanager
async def running(
    server: FakeRoRServer,
    tries: int = 2,
    client_id: str = 'test',
    recordings_folder: Path = NO_RECORDINGS
) -> AsyncIterator[Run]:
    """Run a supervisor, and cancel it at the end"""
    run = Run(server, tries, client_id, recordings_folder)
    run.task = asyncio.create_task(run.supervisor.run())
    try:
        yield run
    finally:
        run.task.cancel()
        async with asyncio.timeout(5):
            await asyncio.gather(run.task, return_exceptions=True)


def drop(server: FakeRoRServer) -> None:
    """Close the connection to the bot"""
    assert server._writer is not None
    server._writer.close()


async def join(
    server: FakeRoRServer,
    auth: AuthStatus = AuthStatus.NONE
) -> None:
    """Join as player 8"""
    player = make_player(auth=auth)
    await server.send(Frame(MessageType.USER_INFO, player.pack(), 8))


async def test_reconnects_after_a_drop(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 60)

    async with running(server) as run:
        await run.wait_for(CONNECTED)
        await join(server)
        assert await ask(server, 8, b'>ping') == b'pong'
        reply = await ask(server, 8, b'>ping')
        assert reply.startswith(b'Slow down!')

        drop(server)
        await run.wait_for(CONNECTED, 2)
        # Player 8 is somebody else now, and has no cooldown.
        await join(server)
        assert await ask(server, 8, b'>ping') == b'pong'

    assert run.states == [
        CONNECTING, CONNECTED, RECONNECTING, CONNECTING, CONNECTED, STOPPED
    ]
    assert run.events[2].reason == 'Server closed the connection'
    assert run.events[-1].reason is None


async def test_statistics_survive_a_drop(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]]
) -> None:
    async with running(server) as run:
        await run.wait_for(CONNECTED)
        users = run.client.server.users
        await join(server)
        assert await ask(server, 8, b'>ping') == b'pong'
        users[8].stats.meters_walked = 5
        # The totals are complete before the bot tries again.
        totals: list[tuple[int, float, int]] = []

        def add_totals(event: SupervisorStateEvent) -> None:
            if event.state is RECONNECTING:
                totals.append((
                    len(users),
                    users.stats.meters_walked,
                    len(users.stats.connection_times),
                ))

        run.supervisor.on_state_change(add_totals)
        server.bot_uid += 10
        drop(server)
        await run.wait_for(CONNECTED, 2)
        assert totals == [(0, 5, 1)]

        # The player never left the server.
        await join(server)
        assert await ask(server, 8, b'>ping') == b'pong'
        assert users[8].stats.meters_walked == 0
        assert users.stats.user_count == 1
        assert users.stats.usernames == {'player'}

    # Stopping the bot completes them too.
    assert users.stats.meters_walked == 5
    assert len(users.stats.connection_times) == 2


async def test_reconnects_after_a_kick(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]]
) -> None:
    async with running(server) as run:
        await run.wait_for(CONNECTED)
        await server.send(Frame(
            MessageType.USER_LEAVE,
            b'kicked',
            run.client.server.unique_id
        ))
        await run.wait_for(CONNECTED, 2)


async def test_connects_after_refusals(
    stopped_server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    open_connection = asyncio.open_connection
    refusals = 0

    async def start_server_after_refusals(*args: Any, **kwargs: Any) -> Any:
        nonlocal refusals
        try:
            return await open_connection(*args, **kwargs)
        except ConnectionRefusedError:
            refusals += 1
            if refusals == 3:
                await stopped_server.start()
            raise

    monkeypatch.setattr(
        asyncio, 'open_connection', start_server_after_refusals
    )

    async with asyncio.timeout(15), running(stopped_server, 4) as run:
        while not run.client.server.is_connected:
            await asyncio.sleep(0.01)

    assert delays == [(1, False), (2, False), (3, False)]
    assert get_errors(caplog) == []


async def test_waits_before_each_new_attempt(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[tuple[str, float]] = []
    delays = iter([30, 90])
    sleep = asyncio.sleep

    async def refuse(*args: Any, **kwargs: Any) -> None:
        steps.append(('attempt', 0))
        raise ConnectionRefusedError

    def get_delay(
        interval: float,
        failures: int,
        *,
        is_server_full: bool
    ) -> float:
        steps.append(('interval', interval))
        return next(delays)

    async def skip_wait(delay: float) -> None:
        # An attempt that doesn't wait for this comes before the step.
        await sleep(0)
        steps.append(('waited', delay))

    monkeypatch.setattr(asyncio, 'open_connection', refuse)
    monkeypatch.setattr(supervisor, 'get_retry_delay', get_delay)
    monkeypatch.setattr(asyncio, 'sleep', skip_wait)

    config = make_config(server, tries=3).model_copy(
        update={'reconnection_interval': 7}
    )
    async with asyncio.timeout(5):
        await ClientSupervisor(config, NO_RECORDINGS).run()

    assert steps == [
        ('attempt', 0),
        ('interval', 7),
        ('waited', 30),
        ('attempt', 0),
        ('interval', 7),
        ('waited', 90),
        ('attempt', 0),
    ]


@pytest.mark.parametrize('tries', [1, 3])
async def test_gives_up_after_every_try(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tries: int
) -> None:
    open_connection = AsyncMock(side_effect=ConnectionRefusedError('refused'))
    monkeypatch.setattr(asyncio, 'open_connection', open_connection)

    async with running(server, tries) as run:
        await run.wait_stopped()

    assert open_connection.await_count == tries
    # It doesn't wait after the last try.
    assert len(delays) == tries - 1
    assert run.events[-1] == SupervisorStateEvent(STOPPED, 'refused')
    (error,) = get_errors(caplog)
    assert error == (
        f'Gave up on {run.client.server.address} after {tries} failures in a '
        "row: ConnectionRefusedError('refused')"
    )


async def test_no_limit_of_tries(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch
) -> None:
    streams = await asyncio.open_connection(server.host, server.port)
    refusals = [ConnectionRefusedError()] * 50
    monkeypatch.setattr(
        asyncio,
        'open_connection',
        AsyncMock(side_effect=[*refusals, streams])
    )

    async with running(server, tries=0) as run:
        await run.wait_for(CONNECTED)
    assert len(delays) == 50


@pytest.mark.parametrize('error', [
    TimeoutError(),
    OSError(errno.ENETUNREACH, 'Network is unreachable'),
])
async def test_retry_after_connect_error(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
    error: OSError
) -> None:
    streams = await asyncio.open_connection(server.host, server.port)
    monkeypatch.setattr(
        asyncio,
        'open_connection',
        AsyncMock(side_effect=[error, streams])
    )

    async with running(server) as run:
        await run.wait_for(CONNECTED)


@pytest.mark.parametrize('request_type', [
    MessageType.HELLO,
    MessageType.USER_INFO,
])
@pytest.mark.parametrize('is_dropped', [True, False], ids=['drop', 'silence'])
async def test_retry_after_failed_handshake(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
    request_type: MessageType,
    is_dropped: bool
) -> None:
    get_reply = server._get_reply
    failures = 0

    def fail_once(frame: Frame) -> Frame | None:
        nonlocal failures
        if frame.type != request_type or failures:
            return get_reply(frame)
        failures += 1
        if is_dropped:
            raise ConnectionError  # closes the connection
        return None

    monkeypatch.setattr(server, '_get_reply', fail_once)

    async with running(server) as run:
        if not is_dropped:
            run.client.server._handshake_timeout = 0.2
        await run.wait_for(CONNECTED)
    assert failures == 1


@pytest.mark.parametrize(('stable_sec', 'expected'), [
    pytest.param(0, [0, 0, 0], id='stable'),
    pytest.param(60, [1, 2], id='short'),
])
async def test_only_a_stable_connection_resets_the_failures(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
    stable_sec: float,
    expected: list[int]
) -> None:
    monkeypatch.setattr(supervisor, 'STABLE_CONNECTION_SEC', stable_sec)

    async with running(server, tries=3) as run:
        for count in range(1, 4):
            await run.wait_for(CONNECTED, count)
            drop(server)
        if stable_sec:
            await run.wait_stopped()
        else:
            await run.wait_for(CONNECTED, 4)

    assert [failures for failures, _ in delays] == expected


@pytest.mark.parametrize('message_type', [
    MessageType.BANNED,
    MessageType.WRONG_PASSWORD,
    MessageType.NO_RANK,
    MessageType.WRONG_VERSION,
    MessageType.WRONG_VERSION_LEGACY,
])
@pytest.mark.parametrize('has_joined', [False, True])
async def test_rejection_stops_at_once(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    caplog: pytest.LogCaptureFixture,
    message_type: MessageType,
    has_joined: bool
) -> None:
    if not has_joined:
        server.user_info_reply = Frame(message_type)

    async with running(server, tries=0) as run:
        if has_joined:
            await run.wait_for(CONNECTED)
            await server.send(Frame(message_type))
        await run.wait_stopped()

    assert run.states == [
        CONNECTING, *([CONNECTED] if has_joined else []), STOPPED
    ]
    assert delays == []
    (error,) = get_errors(caplog)
    assert run.events[-1].reason is not None
    assert error.endswith(f': {run.events[-1].reason}')


async def test_full_server_is_retried(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]]
) -> None:
    server.hello_reply = Frame(MessageType.SERVER_FULL)

    async with running(server, tries=3) as run:
        await run.wait_stopped()

    assert delays == [(1, True), (2, True)]
    assert run.events[-1].reason == 'Server is full'


async def test_other_servers_stay_up(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]]
) -> None:
    banning_server = FakeRoRServer()
    await banning_server.start()
    banning_server.hello_reply = Frame(MessageType.BANNED)
    try:
        run = Run(server)
        banned = Run(banning_server)
        async with asyncio.timeout(10), asyncio.TaskGroup() as tg:
            tasks = [
                tg.create_task(item.supervisor.run()) for item in (banned, run)
            ]
            await tasks[0]
            await run.wait_for(CONNECTED)
            await join(server)
            assert await ask(server, 8, b'>ping') == b'pong'
            tasks[1].cancel()
    finally:
        await banning_server.stop()
    assert banned.states == [CONNECTING, STOPPED]


async def test_bug_in_one_client_leaves_the_other_connected(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    other_server = FakeRoRServer()
    await other_server.start()
    try:
        run = Run(server)
        broken = Run(other_server)
        monkeypatch.setattr(
            broken.client.server,
            '_frame_step_loop',
            AsyncMock(side_effect=KeyError('bug'), __name__='loop')
        )
        async with asyncio.timeout(10), asyncio.TaskGroup() as tg:
            tasks = [
                tg.create_task(item.supervisor.run()) for item in (broken, run)
            ]
            await tasks[0]
            await run.wait_for(CONNECTED)
            await join(server)
            assert await ask(server, 8, b'>ping') == b'pong'
            tasks[1].cancel()
    finally:
        await other_server.stop()
    assert broken.states[-1] is STOPPED


async def test_cancel_while_connected(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]]
) -> None:
    async with running(server) as run:
        await run.wait_for(CONNECTED)
        run.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run.wait_stopped()
        await server.receive(MessageType.USER_LEAVE)

    assert run.states == [CONNECTING, CONNECTED, STOPPED]
    assert delays == []


async def test_cancel_during_a_drop(server: FakeRoRServer) -> None:
    async with running(server) as run:
        await run.wait_for(CONNECTED)
        connection = run.client.server
        # The reader fails and the task is cancelled in the same step.
        connection._reader_task.add_done_callback(
            lambda _: run.task.cancel()
        )
        drop(server)
        with pytest.raises(asyncio.CancelledError):
            await run.wait_stopped()

    assert run.states.count(CONNECTED) == 1
    assert run.states[-1] is STOPPED


async def test_cancel_while_waiting(stopped_server: FakeRoRServer) -> None:
    async with running(stopped_server) as run:
        await run.wait_for(RECONNECTING)
        run.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run.wait_stopped()

    assert run.states == [CONNECTING, RECONNECTING, STOPPED]


async def test_bug_stops_only_its_own_client(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    async with running(server) as run:
        monkeypatch.setattr(
            run.client.server,
            '_frame_step_loop',
            AsyncMock(side_effect=KeyError('bug'), __name__='loop')
        )
        # An error would end the task group that all supervisors share.
        await run.wait_stopped()

    assert run.states[-1] is STOPPED
    assert "KeyError('bug')" in (run.events[-1].reason or '')
    (record,) = (
        record for record in caplog.records
        if 'unexpected error' in record.message
    )
    assert run.client.server.address in record.message
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], ExceptionGroup)


@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
async def test_listener_error_does_not_stop_the_client(
    server: FakeRoRServer,
    caplog: pytest.LogCaptureFixture,
    is_async: bool
) -> None:
    broken = KeyError('broken')

    def fail_to_listen(event: SupervisorStateEvent) -> None:
        if event.state is CONNECTING:
            raise broken

    async def fail_in_task(event: SupervisorStateEvent) -> None:
        await asyncio.sleep(0)
        fail_to_listen(event)

    listener = fail_in_task if is_async else fail_to_listen
    async with running(server) as run:
        run.supervisor.on_state_change(listener)
        await run.wait_for(CONNECTED)
        await join(server)
        assert await ask(server, 8, b'>ping') == b'pong'

    assert run.states == [CONNECTING, CONNECTED, STOPPED]
    (record,) = (
        record for record in caplog.records
        if record.levelno >= logging.ERROR
    )
    assert record.message == (
        "[EVENT] error=KeyError('broken') event='supervisor_state' "
        f'listener={listener.__qualname__!r}'
    )
    assert record.exc_info is not None
    assert record.exc_info[1] is broken


async def test_stable_connection_ends_a_row_of_failures(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(server, tries=2) as run:
        for count, stable_sec in enumerate((60, 0, 60), start=1):
            await run.wait_for(CONNECTED, count)
            monkeypatch.setattr(
                supervisor, 'STABLE_CONNECTION_SEC', stable_sec
            )
            drop(server)
        await run.wait_for(CONNECTED, 4)

    assert [failures for failures, _ in delays] == [1, 0, 1]


async def test_recorder_forgets_the_old_connection(
    server: FakeRoRServer,
    delays: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)

    async with running(server, recordings_folder=tmp_path) as run:
        connection = run.client.server
        emitter = connection._event_emitter
        recorder = run.client.stream_recorder

        await run.wait_for(CONNECTED)
        frame_listeners = len(emitter.listeners(FrameStepEvent.type.value))
        await join(server, AuthStatus.MOD)
        await server.send(VEHICLE_REGISTER)

        # Each command waits for its reply, so the data comes in between.
        await ask(server, 8, f'>record start {SID}'.encode())
        await server.send(VEHICLE_DATA)
        await server.send(VEHICLE_DATA)
        await ask(server, 8, f'>record stop {SID}'.encode())
        (played,) = tmp_path.glob('*.rec')
        played.rename(tmp_path / 'played.rec')
        await server.send(Frame(
            MessageType.CHAT, b'>playback play played.rec', 8
        ))
        async with asyncio.timeout(5):
            while not recorder.playlist:
                await asyncio.sleep(0.01)
        await ask(server, 8, f'>record start {SID}'.encode())
        await server.send(VEHICLE_DATA)
        await ask(server, 8, b'>ping')

        drop(server)
        await run.wait_for(CONNECTED, 2)

        assert recorder.playlist == []
        assert recorder.recordings == {}
        assert emitter.listeners(StreamDataEvent.type.value) == []
        assert len(
            emitter.listeners(FrameStepEvent.type.value)
        ) == frame_listeners
        saved = {path.name for path in tmp_path.iterdir()} - {'played.rec'}
        assert saved == {recorder.last_recording}


@pytest.mark.parametrize(('goodbye', 'reason'), [
    (Frame(MessageType.USER_LEAVE, b'bye', 8), b'player left'),
    (Frame(MessageType.STREAM_UNREGISTER, b'', 8, SID), b'vehicle removed'),
])
async def test_saves_recording_when_its_source_goes_away(
    server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    goodbye: Frame,
    reason: bytes
) -> None:
    monkeypatch.setattr(dispatcher, 'DEFAULT_COOLDOWN_SEC', 0)

    async with running(server, recordings_folder=tmp_path) as run:
        await run.wait_for(CONNECTED)
        await join(server, AuthStatus.MOD)
        await server.send(VEHICLE_REGISTER)
        await ask(server, 8, f'>record start {SID}'.encode())
        await server.send(VEHICLE_DATA)
        await server.send(goodbye)
        message = (await server.receive(MessageType.CHAT)).payload

        (saved,) = tmp_path.iterdir()
        assert message == (
            b'Stopped recording uid=8 sid=12 (%b), saved as %b'
            % (reason, saved.name.encode())
        )
        emitter = run.client.server._event_emitter
        assert run.client.stream_recorder.recordings == {}
        assert emitter.listeners(StreamDataEvent.type.value) == []


@pytest.fixture
def client_filter(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Let `caplog` see the lines as the handlers of `configure_logging` do"""
    client_filter = ClientFilter()
    caplog.handler.addFilter(client_filter)
    with caplog.at_level(logging.DEBUG, 'ror_server_bot'):
        yield
    caplog.handler.removeFilter(client_filter)


def get_client_lines(caplog: pytest.LogCaptureFixture) -> dict[str, str]:
    """Get what the bot logged, by the client that each line shows"""
    lines: dict[str, str] = {}
    for record in caplog.records:
        # `caplog` also has the lines of asyncio.
        if record.name.startswith('ror_server_bot'):
            client = record.__dict__['client']
            lines[client] = f'{lines.get(client, "")}{record.message}\n'
    return lines


async def fail(event: ChatEvent) -> None:
    """A listener that fails after it has started as a task"""
    await asyncio.sleep(0)
    raise RuntimeError(event.message)


async def use_every_logger(
    run: Run,
    server: FakeRoRServer,
    caplog: pytest.LogCaptureFixture
) -> None:
    """Make a client log from its tasks, a timer and a listener, and then
    reconnect"""
    client_id = run.client.id
    await run.wait_for(CONNECTED)
    # This task isn't one of the client's own.
    with log_client(client_id):
        run.client.server.on(ChatEvent, fail)
    player = make_player(f'player-{client_id}')
    await server.send(Frame(MessageType.USER_INFO, player.pack(), 8))
    assert await ask(server, 8, b'>ping') == b'pong'

    unreadable = Frame(MessageType.USER_INFO, b'x', 9)
    # A timer logs how many more there were.
    while 'more unreadable' not in get_client_lines(caplog)[client_id]:
        await server.send(unreadable)
        await asyncio.sleep(0.01)

    drop(server)
    await run.wait_for(CONNECTED, 2)


@pytest.mark.usefixtures('client_filter', 'delays')
async def test_every_line_shows_its_client(
    server: FakeRoRServer,
    other_server: FakeRoRServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(unreadable_packets, 'SUMMARY_INTERVAL', 0.2)

    async with (
        asyncio.timeout(20),
        running(server, client_id='first') as first,
        running(other_server, client_id='second') as second,
        asyncio.TaskGroup() as tg,
    ):
        tg.create_task(use_every_logger(first, server, caplog))
        tg.create_task(use_every_logger(second, other_server, caplog))

    lines = get_client_lines(caplog)
    assert lines.keys() == {'first', 'second'}
    for run, other in ((first, second), (second, first)):
        text = lines[run.client.id]
        for expected in (
            f'player-{run.client.id}',
            f'Connecting to {run.client.server.address}',
            "cmd='ping'",
            '[SEND]',
            "error=RuntimeError('>ping')",  # the listener that failed
            'Reconnecting to',
            'state=stopped',
        ):
            assert expected in text
        assert f'player-{other.client.id}' not in text
        assert other.client.server.address not in text
