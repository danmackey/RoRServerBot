# Audit profile

The `audit` skill and its agents read this file. It holds what is specific to this repo. Keep the headings, because the skill looks them up by name.

## Reference documents

- `docs/architecture.md`: the current and target structure, principles, and settled decisions.
- `docs/protocol.md`: RoRnet facts that the headers don't make obvious.
- `docs/legacy-parity.md`: what the rewrite still lacks. `docs/testing.md`: test tiers and live checks.
- `CLAUDE.md`: conventions, and the rules for the protocol, commands and events.
- The RoRnet 2.45 headers, which are the source of truth for the wire format:
  - `source/protocol/rornet.h` in https://github.com/RigsOfRods/ror-server, for message types and handshake structs.
  - `source/main/network/RoRnet.h` in https://github.com/RigsOfRods/rigs-of-rods, for stream payloads and bitmasks.

## Rules for every agent

- The audited code is `ror_server_bot/`, `tests/`, `tools/`, the task files, CI and the docs. The scripts at the repo root (`RoR_client.py`, `RoRnet.py`, `services_start.py`, `TruckToName.py`, `cr_dict.py`) are the legacy bot. Read them to compare behavior, but report nothing about them.
- You may read the two upstream repositories with `gh api repos/RigsOfRods/<repo>/contents/<path>`, or a local clone if the baseline names one. Never write to them or to `tritonas00/RoRServerBot`.
- Don't start the bot or a server, and don't connect to one.
- Never open `config.yaml`, `.env`, log files or recordings. They can hold a server's address, tokens and password hashes.
- The Discord bridge has only its base so far: the connection, the startup line and `help`. The relay, moderation and other Discord commands are still to come. Their absence isn't a finding.
- Everything from the network is untrusted: the server's messages, and other players' names, chat, streams and vehicle filenames.

## Severity

- **critical:** a player can run a server command or a staff command, write outside the recordings folder, or run code; a secret is exposed to players or in a file that gets shared; recordings are lost or corrupted.
- **high:** a player or a bad packet can stop the bot or disconnect it; a payload that the real server or game reads wrongly; a missing permission check; a command or event that gives a wrong result in ordinary use; a task or connection that leaks or hangs.
- **medium:** a bug in an edge case, a design problem that will cause bugs in the next milestones, a cost that shows at 20 packets a second for each stream, or no tests on a critical path.
- **low:** a small inconsistency, or docs that lag behind the code.
- **info:** an observation.

## System map

- The connection from the socket up: opening, handshake, reading and writing messages, packet handling, events, heartbeat, and closing after an error.
- Chat commands: from a chat message through the dispatcher, permission and cooldown to the reply, and how a reply reaches one player or everyone.
- Users and streams: joining, leaving, registering, stream data, and which stream a player is in.
- Recordings: recording, saving, loading and playback.
- Startup, config validation, several clients in one process, and logging.
- Every place where text or bytes from another player reach a struct, a chat message, a filename, a log or a recording.

## Dimensions

### design: Architecture and operations

Whether the modules under `ror_bot/` own what `docs/architecture.md` says they own; coupling, circular imports and duplicated logic; whether the connection, registry, transport, events and commands can carry the next milestones (the recorder rework, the Discord bridge) without rework. Startup and shutdown, several clients in one process, exit codes, logging that explains a failure, config validation and its side effects, packaging, and whether CI covers what runs in production.

### protocol: RoRnet conformance

Compare the enums, structs, sizes, signedness, bitmasks and encodings with the RoRnet 2.45 headers, and the order and meaning of the handshake and stream messages with the server's and the game's source. Text fields: NUL handling, cutting between whole characters, and length limits. What the bot does with unknown types, short or oversized payloads and trailing data. Whether the bot's own streams, heartbeats and replies are what a real client sends. Claims in `docs/protocol.md` that the upstream source contradicts.

### connection: Async code and connection lifecycle

Tasks that are never awaited, canceled or logged; exceptions that get lost, or that end the wrong thing; races between the reader, heartbeat, frame step, listeners and commands across each `await`; partial state after a failed or repeated connection attempt; timeouts, cancellation and `__aexit__` in every phase; the write lock, `drain` and slow peers; state that grows without a limit; work that blocks the event loop; time measured with a clock that can jump.

### behavior: Commands, users, streams and recordings

Logic bugs in the chat commands, their arguments, cooldowns, permissions and replies; differences from the legacy bot that `docs/legacy-parity.md` doesn't list; current-stream, position and rotation lookups for walkers, drivers and passengers; statistics; users who leave, rejoin or share a name; recording and playback states, timing, repeated or overlapping calls, and compatibility with existing recording files.

### security: Security and untrusted input

Server commands: the server runs a chat message that starts with `!` with the bot's rights, so no message, including each part of a split one, may start with text that a player controls. Permission checks and who counts as staff. Flooding, and input that makes the bot send, store, log or compute too much. Path handling for recordings and logs. Injection into logs. Secrets (server password, its hash, user tokens, the Discord token) in logs, `repr`, errors, recordings, docs, tests and git history. Dependencies and the CI workflow's permissions.

### tests: Tests and quality

Critical paths with no test or a weak one: assertions that can't fail, tests that would pass with the bug present, and mocks that hide the real behavior. Whether the fake server behaves like the real one where tests rely on it. Flaky patterns (real time, ordering, ports, shared state). Differences between Windows and Linux. Dead code and unused helpers; `type: ignore` and `noqa` comments that hide real problems. Start from the coverage gaps in the baseline rather than reading every test file.

### docs: Documentation and spec conformance

Drift between the docs, `CLAUDE.md`, the README, `config.example.yaml` and the code; instructions that no longer work; decisions in `docs/architecture.md` that the code doesn't follow; closed issues in the scope whose acceptance criteria the code doesn't meet.

## Options

None.

## Preflight

- Run `uv sync` in a fresh worktree.
- Close or finish open pull requests that restructure `ror_server_bot/ror_bot/` first.

## Baseline

Run 1 and 2 at the same time, then the rest.

1. `task check:lint`
2. `task test` (record the coverage total and the files below 80%)
3. The result of the latest CI run on `master`: `gh run list --repo danmackey/RoRServerBot --branch master --limit 1`
4. Size: lines of Python under `ror_server_bot/` and `tests/`.
5. If local clones of `ror-server` and `rigs-of-rods` exist on this machine, give their paths and commits, for the agents only. Never put a local path in the report.

## First audit

`f6ce036`, the end of milestone M0. What came before it is mostly the legacy bot, tooling and tests.

## Findings to withhold

This repository is public, so the report is too. Withhold:

- Any weakness in `ror-server` or in the game itself, however small. It belongs in a private report to their maintainers.
- Any unfixed finding of critical or high severity that lets a player or a server attack the bot, its host or other players.
- The address, password, token or any other detail of a real server, and real players' names or ids.
- Local paths.

## Report

- Write it to `docs/audits/<date>-<scope-slug>.md` with LF line endings.
- Branch `docs/audit-<scope-slug>` from `master`, and commit it as `docs: add the <scope> audit report`, at most 72 characters.
- Open the PR against `master` of `danmackey/RoRServerBot`, never upstream (`gh pr create --repo danmackey/RoRServerBot`), with the labels `type: research` and `area: docs`, assigned to danmackey. Don't add Claude attribution to the commit or the PR.

## Issues

- Use the matching form in `.github/ISSUE_TEMPLATE/` (`bug.yml`, `task.yml` or `decision.yml`) and copy its `###` sections. Pass `--repo danmackey/RoRServerBot`.
- Link the findings by full URL to the report's headings once the report's PR is merged, or by finding number until then.
- Labels: the type, the area, `priority: p1` for critical or high, `priority: p2` for medium and `priority: p3` for low, and the size. Assign danmackey.
- Ask which milestone and epic to attach to, unless the user already said, then attach the issue to its epic as a sub-issue.
- Issues are public, so a withheld finding gets none until the user decides how to word it.
