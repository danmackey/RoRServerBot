# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Planning and docs

- **GitHub Issues** on `danmackey/RoRServerBot` hold all planning and task tracking. Read the issue before starting work on it.
- **Milestones** are ordered phases: M0 Foundations, M1 Critical defects and RoRnet 2.45, M2 Command framework, M3 Connection architecture, M4 Resilience and operations, M5 Stream recorder, M6 Discord bridge and moderation, M7 Legacy retirement and 0.1.0, then Backlog. M0 and M1 come first; M2 and M3 don't depend on each other.
- **Epics** (`type: epic`, titled `Epic: P<n> <name>`) are parents, one per phase. Tasks are native sub-issues, each sized for one PR. Tasks from the original plan keep their ID at the front of the title (`P1-4 A reader loop ...`); new issues don't need one.
- **Ordering** uses native "blocked by" relationships, which each issue also lists in its Dependencies section.
- **Labels:** `type:` (task, epic, bug, decision, chore, research), `area:`, `priority:` (p1 needed for its milestone, p2 should have, p3 nice to have), `size:` (s, m, l), `status:` (blocked, needs-decision), and `gate: owner` (the owner approves the plan, PR and merge, even when a session runs on autopilot). Every issue is assigned to danmackey.
- **Format:** new issues use the forms in `.github/ISSUE_TEMPLATE/`. When you create an issue with `gh`, copy the `###` sections from the matching form, attach it to its epic as a sub-issue, and set the milestone, labels and relationships.
- **Decisions** are `type: decision` issues. When one is decided, fill in its Decision section, remove `status: needs-decision`, and close it. Record the outcome in `docs/architecture.md`, with the status of the code.
- A PR body starts with `Closes #N`, and the PR copies the issue's labels and milestone.
- The repository is public. Keep tokens, server passwords and local paths out of issues and docs.
- `docs/architecture.md`: current and target structure, principles, and design decisions. `docs/protocol.md`: RoRnet facts that the headers don't make obvious. `docs/legacy-parity.md`: what the rewrite still lacks. `docs/testing.md`: test tiers and live checks.
- `.claude/audit.md` is the profile for the owner's global `audit` skill, which reviews the whole codebase after an epic. Update it when the structure, the checks or the conventions that it names change. Reports go in `docs/audits/`.

## Commands

Tooling is uv + go-task. Tasks are namespaced (`.taskfiles/check.yml`, `.taskfiles/dev.yml`, `.taskfiles/server.yml`), except `task test` (`.taskfiles/test.yml`). Bare `task` runs `task check:all`.

- `task check:ruff`, `task check:isort`, `task check:types` — the individual checks. `task check:lint` runs all three, and `task check:all` runs `check:lint` and then `task test`. Both stop at the first failure and exit non-zero.
- `task dev:run` — runs `uv run ror-server-bot`, and passes on arguments after `--`. It needs a `config.yaml` in the repo root (see "Running the bot"). It ignores errors and always exits 0, so read its output to see whether the bot failed.
- `task server:start` and `task server:stop` — run a local RoRnet 2.45 server for live checks. See `docs/testing.md`.
- Never run `ruff format`; its output is not the house style. Match the surrounding code by hand (for example, wrapped signatures put one parameter per line) and let `task check:ruff` enforce style. Fix import order with `uv run isort ror_server_bot tests tools`.
- `task test` — runs pytest with coverage. Arguments after `--` go to pytest: `task test -- -m unit`. Tests live in `tests/unit/` and `tests/integration/`, mirroring the package tree, and those of `tools/` in `tests/unit/tools/`; `tests/conftest.py` marks each test by its folder.
- CI (`.github/workflows/ci.yml`) runs `task check:lint` and `task test` on Linux for every push and pull request to `master`.

## Scope

- All work happens in the `ror_server_bot/` package, `tests/`, and `tools/`. The `check:` tasks cover all three.
- The root-level scripts (`RoR_client.py`, `RoRnet.py`, `services_start.py`, `TruckToName.py`, `cr_dict.py`) are the legacy bot from the upstream fork. Read them as a reference when porting behaviour; never edit them.
- The Discord bridge in `ror_server_bot/discord_bridge/` has only its base and the `help` command so far; the legacy scripts are the reference for the rest.

## Code style

- Imports are sorted by isort, not ruff (`I` is not selected). `order_by_type = false` gives case-insensitive ordering: `from enum import auto, Enum, IntEnum`.
- Docstrings are Sphinx style (`:param x:`, `:return:`) with the summary on the opening line. Pydantic fields are documented with a string literal under the field.
- `__all__` in each `__init__.py` is grouped by source module under `# .module` comments, not alphabetised.
- Log with `%`-style lazy arguments and a bracketed tag (`[CHAT]`, `[CMD]`, `[EMIT]`, `[PCKT]`). A new tag must also be added to the highlight keywords in `ror_server_bot/log/logger.py`.
- Each log line shows the id of its client, so don't add the id to a message. The id comes from the context that `ClientSupervisor` sets. A task that a client doesn't start, such as one of the Discord bridge, wraps its work for a client in `with log_client(client.id):`.

## Running the bot

- `ror-server-bot` runs `main()` in `__main__.py`, as does `python -m ror_server_bot`. It loads `config.yaml` from the current directory, or the file from `--config PATH`. Outside the repository, `uv run` also needs `--project` with the path of the repository. `config.yaml` is not tracked; copy `config.example.yaml` to create it. The schema is `ror_server_bot/config/models.py`, and a unit test keeps the sample in step with it, so update the sample when a field changes. The root `configuration-example.xml` belongs to the legacy bot.
- Secrets come from environment variables, then a `.env` file beside the config, then the config itself. `config.example.yaml` documents the names. A new secret field uses the `Secret` type, and is added to `ror_server_bot/config/environment.py` and `_apply_secrets` in `parsers.py`. Config models derive from `ConfigModel`, which keeps rejected values out of validation errors. A validator's own message is still shown, so don't quote a value there that could hold a secret.
- Loading a config only reads: no validator may touch the disk. `parse_file` resolves relative paths against the config file's folder, and `__main__.py` creates the folders. `truck_blacklist` defaults to `truck_blacklist.json`, but the tracked copy is `ror_server_bot/truck_blacklist.json`.
- Running needs a reachable RoR server; the bot opens a raw TCP connection. After a drop, `ClientSupervisor` in `ror_bot/supervisor.py` reconnects it.

## RoRnet protocol

- The target protocol is RoRnet 2.45. For message types and handshake structs, the source of truth is `source/protocol/rornet.h` in https://github.com/RigsOfRods/ror-server. For stream payloads and bitmasks, it's `source/main/network/RoRnet.h` in https://github.com/RigsOfRods/rigs-of-rods, because the server's header is out of date there. Check them rather than trusting the README, which lags behind. See `docs/protocol.md`.
- `MessageType` starts at `HELLO = 1025` and continues with `auto()`. Member order is the wire format; never reorder or insert without checking `rornet.h`.
- Message models declare their layout once, with a wire type on each field (`Int32`, `Annotated[str, CString(40)]`), and `Message` derives `STRUCT_FORMAT` from them. A field without a wire type isn't on the wire. The models are selected by the factories in `ror_bot/models/messages.py`.
- Adding a packet type: add it to `MessageType`, and declare a method of `RoRConnection` with `@handles(MessageType.X)` from `ror_bot/packet_handlers.py`. All messages use the one `Packet` in `ror_bot/models/packets.py`. A type without a handler is logged and skipped, so don't add empty handlers. If the payload is a `UserInfo`, add the type to `Packet.has_secrets`, which keeps it out of the logs. To send a message, use `RoRConnection.send(type, payload, stream_id=...)`.
- Adding a chat command: declare a method of `RoRClient` with `@command(...)` from `ror_bot/commands.py`, and answer with `ctx.reply()`. `CommandDispatcher` checks the permission and argument count first and writes the help. To refuse, raise `InvalidArgumentsError` or `ValueError` (sends the usage) or `CommandError` (sends its message). Don't send errors yourself.
- `RoRConnection` talks upward only through the events in `ror_bot/events.py`, on a pyee `AsyncIOEventEmitter`; `RoRClient` and `StreamRecorder` subscribe with `.on(ChatEvent, listener)`, and the listener takes the one event object. Adding an event: add it to `RoRClientEvent`, declare a frozen dataclass with that `type`, and pass an instance to `_emit`. mypy checks a listener's parameter, and `tests/unit/ror_bot/test_events.py` keeps that check working.

## Discord bridge

- Adding a Discord command: declare a method of a cog in `ror_server_bot/discord_bridge/` with `@commands.hybrid_command(description=...)`, which makes both the slash and the `!` form. The description is what `help` shows. mypy can't infer the types of the decorator, so it needs `# type: ignore[arg-type]`. Add a new cog in `DiscordBridge._create_bot`.
- `DiscordBridge` refuses commands outside the linked channels, logs which form was used, and answers unexpected errors, so a command doesn't. It finds the game server with `get_supervisor(ctx.channel.id)`.
- A failed request to Discord raises one of `REQUEST_ERRORS`. It must never reach a client of a game server.

## Git

- Never commit directly to `master`. Work on a feature branch and open a PR against `master` of `origin` (`danmackey/RoRServerBot`).
- `upstream` (`tritonas00/RoRServerBot`) is the fork parent; never push or open PRs there. `gh pr create` may default to it, so pass `--repo danmackey/RoRServerBot`. The same goes for `gh issue create`.
- Branch names are `<type>/<short-kebab-description>`, for example `feat/discord-bridge` or `fix/reconnect-after-drop`.
- Commits follow Conventional Commits: `<type>(<optional scope>): <imperative subject>`, lowercase, no trailing period, at most 72 characters, for example `fix(connection): retry after server drop`. Mark breaking changes with `!`.
- Types for both: `feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`. History before this convention uses plain imperative subjects; do not rewrite it.
