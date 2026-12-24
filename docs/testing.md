# Testing

This page describes the test tiers, and the live checks that tests can't replace.

To run the tests, use `task test`. Arguments after `--` go to pytest, so `task test -- -m unit` runs one tier.

Each tier has only a placeholder test so far. [P0-2](https://github.com/danmackey/RoRServerBot/issues/10) adds the protocol tests, and [P0-3](https://github.com/danmackey/RoRServerBot/issues/11) adds the fake server.

## Test tiers

| Tier | Folder | Covers |
|---|---|---|
| Unit | `tests/unit/` | Message models, the command dispatcher, the user registry, and the recorder's states |
| Integration | `tests/integration/` | The handshake, reader loop, and reconnecting, against a scripted fake server |

A test gets its tier's marker from its folder, through `tests/conftest.py`, so don't set the marker by hand.

The fake server is an `asyncio.start_server` fixture that speaks the handshake. A test can send any packet from it and read what the bot sent.

If a test exposes a known defect, mark it `xfail(strict=True)` and name the task that fixes it. The fix then has to remove the marker.

## Live checks

A fake server can't prove that the bot works with the real one. The issues call out these checks where they apply. They need a RoRnet 2.45 server:

- **Reader loop:** 30 minutes on a server with players who drive vehicles, with no reader exit in the log.
- **Protocol version:** a completed handshake.
- **Discord bridge and vehicle bans:** each command, compared with the state of the game.
- **Before the legacy bot is deleted:** about one week in normal use, with Discord connected.

Use the smallest server that proves the point:

| Server | Use it for |
|---|---|
| Local, in Docker or from a Windows executable ([issue 104](https://github.com/danmackey/RoRServerBot/issues/104)) | The handshake, reconnecting, commands, and moderation |
| The owner's password-protected test server | Checks over a real network, and checks that need players |

Ask the owner for the test server's address and password. Never put them in the repository or an issue.

## Discord

To test the Discord bridge, use a separate Discord application and a test server:

- Create an application with its own token. Never point a development run at the production Discord server.
- Turn on the **Message Content Intent** for the application. The bridge needs it to relay channel messages and to read `!command` text.
- Test formatting and routing with a stub Discord client, and keep live checks to a short list per task.
