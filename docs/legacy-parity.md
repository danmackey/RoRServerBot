# Legacy parity

This table lists what the legacy bot does and where the rewrite stands, as of October 12, 2026. When a task changes a row, update the row in the same pull request.

[P7-1](https://github.com/danmackey/RoRServerBot/issues/80) checks every row before the legacy scripts are deleted. By then, each row is either ported or dropped by a recorded decision.

| Legacy feature | Status | Tasks |
|---|---|---|
| Handshake, chat stream, and character stream | Ported | None |
| User and stream tracking | Ported | None |
| Announcements | Ported, with a configurable color | None |
| Distance statistics | Ported, but nothing displays them | [P6-5](https://github.com/danmackey/RoRServerBot/issues/74) |
| Stream recording and playback | Ported with JSON files. Custom filenames and looping are missing | [P5-7](https://github.com/danmackey/RoRServerBot/issues/67) |
| Legacy `.rec` recordings | Dropped on October 12, 2026 | [P5-9](https://github.com/danmackey/RoRServerBot/issues/69) |
| `ping`, `brb`, `afk`, `back`, `gtg`, `version`, `countdown`, `record`, `playback`, `help` | Ported, with the prefix `>` instead of `-` | [P2-4](https://github.com/danmackey/RoRServerBot/issues/33) |
| `getpos` | Ported without the `getpos SID` form | [P2-9](https://github.com/danmackey/RoRServerBot/issues/38) |
| `police`, `ems`, `fire`, `rip`, `kickme`, `fps`, `pong`, `countdown2`, and wrong-prefix hints | Missing | [P2-9](https://github.com/danmackey/RoRServerBot/issues/38) |
| `say`, `give`, and `r` | Dropped. They only reply that the command is disabled | None |
| Splitting long chat messages | Missing | [P2-8](https://github.com/danmackey/RoRServerBot/issues/37) |
| Bot position per server | Missing. The legacy bot hardcodes it | [P3-7](https://github.com/danmackey/RoRServerBot/issues/45) |
| Reconnecting after a drop | Missing. The retry of the first connection is also broken | [P1-5](https://github.com/danmackey/RoRServerBot/issues/22), [P4-1](https://github.com/danmackey/RoRServerBot/issues/51) |
| Other servers stay up when one fails | Missing | [P1-4](https://github.com/danmackey/RoRServerBot/issues/21), [P4-2](https://github.com/danmackey/RoRServerBot/issues/52) |
| XML config | Dropped on October 12, 2026 | [P4-5](https://github.com/danmackey/RoRServerBot/issues/55) |
| RoRnet 2.45 (upstream) | Missing | [P1-8](https://github.com/danmackey/RoRServerBot/issues/25) |
| Bundle stream names (upstream) | Ported | [P1-9](https://github.com/danmackey/RoRServerBot/issues/26) |
| Discord relay: chat, joins, leaves, vehicle spawns, errors, and network quality | Missing | [P6-1](https://github.com/danmackey/RoRServerBot/issues/70), [P6-2](https://github.com/danmackey/RoRServerBot/issues/71), [P6-3](https://github.com/danmackey/RoRServerBot/issues/72) |
| `!msg`, `!rawmsg`, `!say`, `!warn`, `!kick`, `!ban`, `!bans`, `!unban` | Missing | [P6-4](https://github.com/danmackey/RoRServerBot/issues/73) |
| `!list`, `!playerlist`, `!info`, `!stats`, `!fps` | Missing | [P6-5](https://github.com/danmackey/RoRServerBot/issues/74) |
| `!connect`, `!disconnect`, `!serverlist`, `!shutdown` | Missing | [P6-6](https://github.com/danmackey/RoRServerBot/issues/75) |
| `!help` | Missing | [P6-1](https://github.com/danmackey/RoRServerBot/issues/70) |
| `!api` | Missing | [P6-9](https://github.com/danmackey/RoRServerBot/issues/78) |
| Vehicle bans with automatic kicks: `!banvehicle`, `!unbanvehicle`, `!vehiclebans` | Missing | [P6-7](https://github.com/danmackey/RoRServerBot/issues/76) |
| Relay of `game.message(...)` from server scripts | Missing | [P6-8](https://github.com/danmackey/RoRServerBot/issues/77) |
| Server query without joining (`knockServer`) | Not needed. Nothing in the legacy bot calls it | [P6-10](https://github.com/danmackey/RoRServerBot/issues/79) |

The rewrite also has chat commands that the legacy bot doesn't: `movebot`, `rotatebot`, `getrot`, `recordings`, `prefix`, and help for each command.

## Where to look in the legacy code

| Feature | Location |
|---|---|
| Chat commands | `eventHandler.on_chat` in `RoR_client.py` |
| `game.message(...)` relay | `on_game_cmd` in `RoR_client.py` |
| Relay to Discord | `Discord_Layer` in `RoR_client.py` |
| Discord commands and vehicle bans | `Main` in `services_start.py` |
