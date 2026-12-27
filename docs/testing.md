# Testing

This page describes the test tiers, and the live checks that tests can't replace.

To run the tests, use `task test`. Arguments after `--` go to pytest, so `task test -- -m unit` runs one tier.

## Test tiers

| Tier | Folder | Covers |
|---|---|---|
| Unit | `tests/unit/` | Message models, the command dispatcher, the user registry, the recorder's states, and the [local server](#local-server) script's checks |
| Integration | `tests/integration/` | The handshake, reader loop, and reconnecting, against a scripted fake server |

A test gets its tier's marker from its folder, through `tests/conftest.py`, so don't set the marker by hand.

The fake server is the `server` fixture, a `FakeRoRServer` from `tests/integration/fake_server.py`. It listens on a free port and answers the handshake by itself, and sends the bot its own user info and stream registrations after its first stream data. The rest is up to the test:

- To send a message to the bot, use `send()` with a `Frame`. The type can be a number that the bot doesn't know. To send raw bytes, such as part of a message, use `send_bytes()`.
- To read what the bot sent, use `receive()` with a message type. It waits for the next message of that type.
- To reject the bot or leave it without an answer, set `hello_reply` or `user_info_reply` before it connects.
- To send another message in the same write as a handshake reply, add it to `follow_ups` under the type of the bot's request.
- To change the bot's rights after it joins, set `bot_auth` and send `make_bot_info()`.
- To refuse connections at first, use the `stopped_server` fixture and call `start()` later.

To check reconnecting, run a `ClientSupervisor` with the `running()` helper in `tests/integration/ror_bot/test_supervisor.py`. A `RoRClient` makes only one attempt.

Enter a `RoRConnection` or `RoRClient` through the `connected()` helper. It fails the test if the block takes longer than 15 seconds, so that a broken handshake or exit can't hang the run.

A test that runs the bot as a process, such as those in `tests/integration/test_main.py`, starts it through `bot_process()`, which has a time limit too. Wait for the bot with `wait_until_joined()` instead of `receive()`, because the start alone can take longer than 5 seconds on a busy machine.

If a test or its cleanup runs for 5 minutes, pytest prints every stack and ends the whole run with an error. The limit is `faulthandler_timeout` in `pyproject.toml`.

If a test exposes a known defect, mark it `xfail(strict=True)` and name the task that fixes it. The fix then has to remove the marker.

## Continuous integration

GitHub Actions runs `task check:lint` and `task test` on Linux for every push and pull request to `master`. The workflow is `.github/workflows/ci.yml`. To run the same checks before you push, use `task check:all`.

`task check:lint` runs ruff, isort, and mypy on `ror_server_bot/`, `tests/`, and `tools/`, so an error in a test file or in the local server's script fails it too. On Linux, and so in CI, mypy skips the script's Windows-only code. To check that part, run the task on Windows.

## Live checks

A fake server can't prove that the bot works with the real one. The issues call out these checks where they apply. They need a RoRnet 2.45 server:

- **Reader loop:** 30 minutes on a server with players who drive vehicles, with no reader exit in the log.
- **Protocol version:** a completed handshake.
- **Discord bridge and vehicle bans:** each command, compared with the state of the game.
- **Before the legacy bot is deleted:** about one week in normal use, with Discord connected.

Use the smallest server that proves the point:

| Server | Use it for |
|---|---|
| [Local](#local-server), in Docker or from a Windows executable | The handshake, reconnecting, commands, and moderation |
| The owner's password-protected test server | Checks over a real network, and checks that need players |

Ask the owner for the test server's address and password. Never put them in the repository or an issue. Keep the password in a `.env` file or an environment variable.

### Local server

To start a server and wait until it answers, run `task server:start`. It needs Docker, and builds the server from a pinned commit the first time. The output shows the address to put in the bot's `config.yaml`, and where the server's log is. If you don't have a `config.yaml` yet, copy `config.example.yaml`. The sample also explains how to keep the password and token in a `.env` file. To stop the server, run `task server:stop`.

Each worktree has its own server on a free port, so several can run at once. If you start the server again, it replaces the one that the worktree already has and clears its bans and log. If you ask for a different port and it's in use, the start fails and the running server stays up.

Pass options after `--`, for example `task server:start -- --max-clients 2`:

| Option | Effect |
|---|---|
| None | Anyone can join, up to 16 players |
| `--password <password>` | Rejects other passwords with `WRONG_PASSWORD` |
| `--ranked-only` | Rejects users without an authentication status with `NO_RANK` |
| `--max-clients <number>` | Rejects further players with `SERVER_FULL`. The server's minimum is 2 |
| `--admin-token <token>` | Makes the user with this token an admin, which moderation commands need. Admins can also join a ranked-only server |
| `--port <port>` | Uses a fixed port from 12000 to 12999, for example to restart the server under a running bot |

The admin token is any text that you make up. Set the same value as the bot's `token`. The server's authorization file holds the token in the [form that the bot sends](protocol.md#handshake), not the plain text. Don't use a real user token.

To run a Windows build of the server instead of Docker, set the `ROR_SERVER_EXE` environment variable to the path of a RoRnet 2.45 `rorserver.exe`. That server listens on every network interface and announces itself on the local network, while the Docker one is reachable only from your machine.

The local server never appears in the public server list, and doesn't send user names or tokens to it. No user is ranked on it, because it can't look them up.

The tests never start this server or call Docker. If you change how `tools/ror_server/server.py` starts or stops it, run both tasks by hand.

## Discord

To test the Discord bridge, use a separate Discord application and a test server:

- Create an application with its own token. Never point a development run at the production Discord server.
- Turn on the **Message Content Intent** for the application. The bridge needs it to relay channel messages and to read `!command` text.
- Set `discord_guild_id` to the test server's id, and `discord_channel_id` of each client to a channel in it.
- Test formatting and routing with a stub Discord client, and keep live checks to a short list per task. In `tests/unit/discord_bridge/test_bridge.py`, the `tester` fixture calls the real commands in both forms without a network, and collects the answers.
