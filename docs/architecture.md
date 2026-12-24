# Architecture

RoRServerBot joins Rigs of Rods (RoR) multiplayer servers as a client. It answers chat commands, makes announcements, and records and replays vehicle streams.

The repository holds two bots:

- **The rewrite** (`ror_server_bot/`): asyncio, pydantic models, an event emitter, and JSON recordings. All new work happens here.
- **The legacy bot** (the scripts at the repository root): threaded and untyped, inherited from the `tritonas00/RoRServerBot` fork. It has features that the rewrite lacks, such as the Discord bridge. It's the reference for porting them.

The goal is for the rewrite to replace the legacy bot on RoRnet 2.45, and then to delete the legacy scripts. [GitHub issues](https://github.com/danmackey/RoRServerBot/issues) track that work. [Legacy parity](legacy-parity.md) lists what's missing.

These are outside the goal:

- Features that the legacy bot doesn't have.
- RoRnet versions older than 2.45.

## Current structure

| Component | Responsibility |
|---|---|
| `RoRConnection` | Socket, handshake, reader loop, heartbeat, users, streams, statistics, and the bot's character |
| `RoRClient` | Chat commands and announcements for one server |
| `StreamRecorder` | Recording and playback |
| `ror_bot/models/` | Packets, message structs, and stream data |
| `config/` | Config models and file parsers |

`RoRConnection` publishes `RoRClientEvents` through a pyee `AsyncIOEventEmitter`. `RoRClient` and `StreamRecorder` subscribe to it. This separation is the main design decision of the rewrite: the recorder and the Discord bridge can each listen to a connection without changing it.

## Target structure

The event emitter stays. `RoRConnection` splits by responsibility, and both dispatch mechanisms become registries.

| Component | Responsibility | Replaces |
|---|---|---|
| `RoRTransport` | Socket, framing, `send`, and the reader loop | Part of `RoRConnection` |
| `UserRegistry` | Users and their streams, exposed as `User` objects | The one-line getters on `RoRConnection` |
| `RoRConnection` | Handshake, packet handlers, and events | The rest of `RoRConnection` |
| `BotCharacter` | Position, rotation, and heartbeat | Three copies of the position packet code |
| Packet handler registry | `@handles(MessageType.X)` on methods | The empty packet subclasses, the tagged union, and the standard library's `singledispatchmethod` |
| Command registry | `@command(...)` with usage, permission, and argument limits | The `singledispatchmethod` in `utils.py` and the checks repeated in each handler |
| `ClientSupervisor` | Reconnecting with backoff, one per server | The retry loop in `RoRClient` |
| `StreamRecorder` | Recording and playback | The same class, repaired |
| `DiscordBridge` | Chat relay and Discord commands | `Discord_Layer` and `Main` in the legacy bot |

Two more changes go with the split:

- **Pure wire models.** Message models hold only what's in the packet. `position`, `rotation`, and `actor_type` move to a `Stream` object that wraps the stream register.
- **Typed events.** Each event carries one frozen dataclass instead of positional arguments, so mypy can check listeners.

## Principles

- **Tests come with the change.** Every defect fix includes a test that fails without it.
- **The reader loop doesn't stop on bad input.** Only a connection error or an explicit rejection ends a connection. One connection ending never affects another.
- **Declare once, enforce in one place.** Permissions, argument counts, help text, and struct layouts are metadata on a registry entry or a field, not code repeated in each handler.
- **The legacy scripts are read-only** until they're deleted.

## Design decisions

These were settled on October 12, 2026. Open decisions are issues with the `type: decision` label.

| Topic | Decision | Reason |
|---|---|---|
| Command prefix | `-` by default, configurable per client | The legacy bot uses `-`. The rewrite's `>` is also a common quoting character |
| Legacy chat commands | Ported, except `-say`, `-give`, and `-r` | Those three only reply that the command is disabled |
| Config formats | YAML and JSON. XML is dropped, with no converter | The rewrite's XML parser expects a layout that no file uses |
| Legacy recordings | Not supported, with no converter | They're pickle files. Unpickling a file chosen from chat can run arbitrary code |
| Discord commands | Each works as a slash command and as a legacy `!command`, defined once with `@commands.hybrid_command` | The two forms can't drift apart |
| Vehicle ban file | A flat JSON list of truck filenames, matched without regard to case, under the `truck_blacklist` config name | It's the shape of the tracked file. A list of objects is only needed to store a reason per entry |
| Discord threading | One more asyncio task beside the clients | discord.py uses asyncio, so the legacy queues and `run_coroutine_threadsafe` calls aren't needed |
| `MSG2_NO_RANK` | Fatal, and not retried | The server requires a user token, so another attempt gets the same answer |
