# Architecture

RoRServerBot joins Rigs of Rods (RoR) multiplayer servers as a client. It answers chat commands, makes announcements, and records and replays vehicle streams.

The repository holds two bots:

- **The rewrite** (`ror_server_bot/`): asyncio, pydantic models, an event emitter, and JSON recordings. All new work happens here.
- **The legacy bot** (the scripts at the repository root): threaded and untyped, inherited from the `tritonas00/RoRServerBot` fork. It has features that the rewrite lacks, such as the Discord bridge. It's the reference for porting them.

The goal is for the rewrite to replace the legacy bot on RoRnet 2.45, and then to delete the legacy scripts. [GitHub issues](https://github.com/danmackey/RoRServerBot/issues) track that work. [Legacy parity](legacy-parity.md) lists what's missing.

These are outside the goal:

- Features that the legacy bot doesn't have, except recording other players' vehicles and characters.
- RoRnet versions older than 2.45.

## Current structure

| Component | Responsibility |
|---|---|
| `RoRTransport` | The socket, framing, `send` with a time limit, and the loop that reads packets. It knows nothing about users or streams |
| `RoRConnection` | Handshake, packet handlers, and events. It opens a new `RoRTransport` for each attempt |
| `UserRegistry` | The users on the server by uid, as `User` objects, the lookup of the stream that a user is using, and the statistics of every player who joined. When a connection ends, it forgets the users and adds their statistics to the totals |
| `BotCharacter` | The bot's position, rotation, and heartbeat. The values are stored on the bot's own `Stream`. Each connection gets a new one, at the spawn position from the config |
| `event_loop.py` | The event loop that the bot runs on. It looks hostnames up in a thread that the exit doesn't wait for |
| `ClientSupervisor` | Connects the client of one server, and reconnects it with backoff until the server rejects it or too many attempts in a row fail. It reports its state to listeners. An unexpected error stops only its own client |
| `RoRClient` | Chat command handlers and announcements for one server. It can connect again after a drop, and forgets cooldowns, playbacks, and recordings in between |
| `CommandRegistry` | Finds the `@command(...)` methods of `RoRClient`, with their usage, permission, and argument limits |
| `CommandDispatcher` | Checks cooldowns, permissions, and arguments, calls the command's handler, and answers errors |
| `chat.py` | Splits long replies into chat messages that the game can show, and cuts text to a number of bytes |
| `packet_handlers.py` | Finds the `@handles(MessageType.X)` methods of `RoRConnection`, one for each message type |
| `UnreadablePacketLog` | Logs the packets that `RoRConnection` can't read, with a limit on how often |
| `StreamRecorder` | The recordings folder, the active recordings by user id and stream id, and the active playbacks. It saves a recording and announces the file when the player leaves, the vehicle is removed, or the recording is full. One thread, which all clients share, saves and loads the files in order, so that they don't hold up the event loop |
| `Recording` | The user, stream register, and frames of a recording, as plain data that it saves and loads |
| `RecordingSession` | Captures the frames of one stream of a user from the events of `RoRConnection` |
| `PlaybackSession` | Registers a stream of the bot, and sends the frames of a recording when they're due |
| `events.py` | A dataclass for each event that `RoRConnection` emits |
| `listener.py` | Calls a listener of `RoRConnection` or `ClientSupervisor`, and logs its error with the names of the event and the listener |
| `enums.py` | The message types, status flags, and bitmasks of RoRnet, the names of the events, and the chat colors |
| `ror_bot/models/` | Packets, message structs, and stream data. The models hold only what's in the packet |
| `User` and `Stream` | A player, and each of their streams: the stream register, with the position, rotation, and actor type that aren't in the packet |
| `DiscordBridge` | Connects to one Discord server, finds the game server by the id of a channel, and posts a line in each channel when the bot starts. It refuses commands in other channels, logs each call, and answers errors. A problem with Discord ends or delays only the bridge |
| `discord_bridge/information.py` | The Discord commands that show information, as a cog. Each group of commands gets its own cog |
| `log/` | Sets up the console and the log file, and shows the id of the client on each line. `ClientSupervisor` sets the id with `log_client`, and asyncio passes it on to every task and timer that starts from there |
| `config/` | Config models, file parsers, and the secrets from the environment. Loading a config only reads. `__main__.py` and `configure_logging` create the folders |

`RoRConnection` publishes the events in `ror_bot/events.py`. Each one is a frozen dataclass, such as `ChatEvent`, and a listener takes that object as its only argument. The `on`, `once`, and `remove_listener` methods are a typed facade over a pyee `AsyncIOEventEmitter`, so mypy rejects a listener for the wrong event. `RoRClient` and `StreamRecorder` subscribe to it. This separation is the main design decision of the rewrite: the recorder and the Discord bridge can each listen to a connection without changing it.

## Target structure

The connection layer and the base of the Discord bridge have their target structure: `RoRTransport`, `RoRConnection`, `UserRegistry`, `BotCharacter`, and the event emitter stay as they are. These components are still to come:

| Component | Responsibility | Replaces |
|---|---|---|
| `StreamRecorder` | Recording and playback | The same class, repaired |
| `DiscordBridge` | The chat relay, and the commands other than `help` | `Discord_Layer` and `Main` in the legacy bot |

## Principles

- **Tests come with the change.** Every defect fix includes a test that fails without it.
- **The reader loop doesn't stop on bad input.** Only a connection error or an explicit rejection ends a connection. One connection ending never affects another.
- **Declare once, enforce in one place.** Permissions, argument counts, help text, and struct layouts are metadata on a registry entry or a field, not code repeated in each handler.
- **The legacy scripts are read-only** until they're deleted.

## Design decisions

Open decisions are issues with the `type: decision` label.

The status shows whether the code follows a decision. **Pending** means that the bot doesn't do it yet, and links to the issue that adds it. When a pull request implements a decision, it also updates the status here.

| Topic | Decision | Status | Reason |
|---|---|---|---|
| Command prefix | `-` by default, configurable per client | Done | The legacy bot uses `-`. The rewrite's first prefix, `>`, is also a common quoting character |
| Legacy chat commands | Ported, except `-say`, `-give`, and `-r` | Done | Those three only reply that the command is disabled |
| The server's `!` commands | Not listed by the bot's `help`. A few get a "Wrong prefix" hint if a player uses the bot's prefix | Done | The server lists its own with `!help`, and the commands of server scripts differ from server to server |
| Config formats | YAML and JSON. XML is dropped, with no converter | Done | The rewrite's XML parser expected a layout that no file used |
| Legacy recordings | Not supported, with no converter | Done. Playing one replies that the file is unreadable | They're pickle files. Unpickling a file chosen from chat can run arbitrary code |
| Discord commands | Each works as a slash command and as a legacy `!command`, defined once with `@commands.hybrid_command` | Done for `help`. The other commands are still to come | The two forms can't drift apart |
| Vehicle ban file | A flat JSON list of truck filenames, matched without regard to case, under the `truck_blacklist` config name | Pending: [#76](https://github.com/danmackey/RoRServerBot/issues/76). The bot reads `truck_blacklist` from the config, but not the file | It's the shape of the tracked file. A list of objects is only needed to store a reason per entry |
| Discord threading | One more asyncio task beside the clients | Done | discord.py uses asyncio, so the legacy queues and `run_coroutine_threadsafe` calls aren't needed |
| `MSG2_NO_RANK` | Fatal, and not retried | Done | The server requires a user token, so another attempt gets the same answer |
| Messages from the server (source `-1`) | Relayed, but never looked up as a user or run as commands | Partly done. The relay to Discord is pending: [#71](https://github.com/danmackey/RoRServerBot/issues/71) | A pseudo-user would need an exception in every list and count |
| Command errors | Private replies, sent with the server's `!say` command. Public chat where the bot isn't a moderator or admin | Done | Private replies are quieter on a busy server, and RoRnet private messages don't reach the recipient |
| Multi-line and long replies | One chat message per line, with at most 100 characters of text. Later messages start with `\| `. Error replies are always one message of at most 255 bytes | Done | The game doesn't wrap long lines, and the marker keeps a player's text from running a server command. A player can't make the bot flood the chat with an error that repeats a long line |
| Events | pyee, behind a thin typed facade | Done | It's a small step, and the facade makes a later switch cheap |
| Reconnecting | The bot gives up after `reconnection_tries` failures in a row. `0` means it retries forever. The default is 10, about 20 minutes. A connection that lasts a minute ends the row | Done | It keeps the legacy behavior and covers both cases |
| Connection objects | A reconnect resets the `RoRConnection` instead of building a new one | Done | Listeners and statistics carry over. The statistics can stay in the `UserRegistry` |
| Who counts in the statistics | Every visit of a player, but not the bot. A player who stays on the server while the bot reconnects is still on the same visit | Done | The bot would add a user with each reconnect, and lower the averages per player |
| Exit | On Control+C or `SIGTERM`, the bot leaves every server within about 3 seconds, closes Discord within another 2, and exits with code 0. If every enabled client stops by itself, the code is 1. If the config can't be loaded, or disables every client, it's 2 | Done | A process manager can tell a request from a failure, and a failure from a config that needs a fix |
| Rejections | `SERVER_FULL` is retried, after at least a minute. The other rejections stop the client. A kick is retried, because the server sends it like any other disconnect | Done | Only a full server changes by itself |
| Secrets | Environment variables, then a `.env` file beside the config, then the config file. The names contain the client's id, such as `ROR_BOT_CLIENT_MY_SERVER_PASSWORD` | Done | The config file can be shared without them. An id stays the same when the order of the clients changes |
| Compressed logs | Dropped | Done | Rotation already limits the size, with `log_file_max_bytes` and `log_file_backup_count` |
| Recording | Staff can record any player's vehicle or character | Partly done. Staff can record any vehicle by its stream and user id. Characters are pending: [#105](https://github.com/danmackey/RoRServerBot/issues/105) | It goes beyond the legacy bot, by choice |
| Recordings from other versions | A recording plays only if the bot can read its format version, and its RoRnet version is the current one | Done | The game defines the last part of each frame, which the bot only passes on. RoRnet 2.45 [encodes it in another way](protocol.md#sources-of-truth) than 2.44, so an older recording would show a distorted vehicle |
| Length of a recording | At most 18,000 frames, which is at least 30 minutes. Then the bot stops and saves it | Done | A forgotten recording can't fill the memory. The limit counts frames, because the memory depends on them and their times come from the player |
| Looping playbacks | `playback play` plays a recording once and then removes the vehicle. `playback play [filename] loop` repeats it until staff stop it | Done | A forgotten playback doesn't stay on the server. The legacy bot always repeated it |
| Recording filenames | `record start` takes a filename that isn't a number, and refuses one that is taken. The bot adds `.rec` if it's missing | Done | Numbers are stream and user ids. No command can replace a recording |
| Playbacks after a reconnect | They stay stopped until staff restart them | Done | Nothing appears on the server without someone asking for it |
| Discord relay | Set per game server with `discord_relay`: `all` (default) relays every message, and `command` relays only `/msg` and `!msg` | Pending: [#72](https://github.com/danmackey/RoRServerBot/issues/72). The config has no `discord_relay` yet | Channels differ in how they're used |
| Moderating from Discord | A role id in the config, set per game server | Pending: [#73](https://github.com/danmackey/RoRServerBot/issues/73) | Game moderators aren't always Discord moderators |
| Discord servers | One, set in the config as `discord_guild_id`. The id lives in one place, and commands find the game server by channel id | Done | Supporting several later stays a small change |
| Retiring `!` commands | When the logs show that nobody uses them | Pending. The logs exist, and the `!` form stays until they show it | The bridge logs which form each command was called with |
| Upstream | The fork stands alone | No code needed | It replaces the whole bot |
| License | GPL-3.0-only for the whole repository | Pending: [#83](https://github.com/danmackey/RoRServerBot/issues/83) | The bot was built on GPLv3 code from `ror-server`, which states version 3 without "or later" |
