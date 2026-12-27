# RoRnet protocol notes

The bot targets RoRnet 2.45. These notes cover what the headers don't make obvious. They were checked against `ror-server` commit `c47a0c3` and `rigs-of-rods` commit `27442a6c5`.

## Sources of truth

No single header is correct for everything:

| For | Use |
|---|---|
| Message types and handshake structs | `source/protocol/rornet.h` in [ror-server](https://github.com/RigsOfRods/ror-server) |
| Stream payloads and bitmasks | `source/main/network/RoRnet.h` in [rigs-of-rods](https://github.com/RigsOfRods/rigs-of-rods) |

The server passes vehicle state through without reading it, and its header is out of date there. It still has the `Netmask` layout from before 2.44, and its `VehicleState` has no `lightmask`. The bot's `NetMask` and `LightMask` follow the client header.

If a header and the bot disagree, trust the header.

No header describes the node positions at the end of a vehicle's stream data. They're written in `source/main/physics/Actor.cpp` of `rigs-of-rods`. RoRnet 2.44 sends them as `short` values with a scale that depends on the vehicle, and 2.45 sends half floats of the same size.

## Struct layout

- The C structs use `#pragma pack(1)`, so they have no padding. Python formats need a `<` prefix to match. Without it, `struct` uses native alignment, which can add padding.
- Strings are fixed-size and end at the first NUL. The bytes after that NUL aren't guaranteed to be zero, so read them with `split('\x00', 1)[0]`, not `strip('\x00')`.
- `MessageType` starts at `HELLO = 1025`, and each later member is one higher. The member order is the wire format.
- `RORNET_MAX_MESSAGE_LENGTH` is 8192 bytes.

## Packet source

`Header.source` is a signed `int32`. The comment in the header says that `0` is the server, but the server uses two values for itself:

| Source | Sent with |
|---|---|
| `0` | Handshake rejections, such as `BANNED`, `SERVER_FULL`, and `NO_RANK` |
| `-1` | Server chat, script commands (`GAME_CMD`), and `NET_QUALITY` |

In a `WELCOME` packet, the source is the user id that the server assigned to the bot. If you unpack the field as unsigned, `-1` arrives as user 4294967295.

## Handshake

1. The client sends `HELLO` with its protocol version.
2. The server replies with `HELLO` and a `ServerInfo`, or with a rejection.
3. The client sends `USER_INFO`.
4. The server replies with `WELCOME` and the final `UserInfo`, or with a rejection.

In `USER_INFO`, both the user token and the server password travel as uppercase SHA-1 hex, never as plain text. The game encodes an empty value too, so a client without a token sends the hash of the empty string. The server's authorization file lists tokens in the same form.

These replies are rejections:

- **`SERVER_FULL`**: no free slot. Trying again later can work.
- **`WRONG_PASSWORD`**, **`BANNED`**, and **`WRONG_VERSION`**: trying again gives the same answer.
- **`NO_RANK`** (1046): the server accepts only ranked users, and the user has no authentication status. The bot needs a user token.
- **`WRONG_VERSION_LEGACY`** (1003): the wrong-version reply from servers on RoRnet 2.38 and earlier. The headers call it `MSG2_WRONG_VER_LEGACY`.

## Payload sizes

A payload of zero bytes is valid. Handshake rejections have none, and `USER_LEAVE` carries a reason that can be empty.

TCP can split a payload across segments, which is common for vehicle data. Read it with `readexactly()`, not `read()`.

The bot ends the connection if a header's size is above `RORNET_MAX_MESSAGE_LENGTH`, because the header can't be right and the start of the next message is unknown.

A server and a game client only send messages shorter than `RORNET_MAX_MESSAGE_LENGTH`, including the 16-byte header. So the longest payload that reaches other players is 8,175 bytes, or `RORNET_MAX_PAYLOAD_LENGTH`. `send_chat` cuts longer text.

## Messages the bot can't handle

The bot skips a message with an unknown type or a payload that it can't read, and logs it with the `[PCKT]` tag. Because it reads the payload first, the next message still starts in the right place. Only a connection error, a rejection, or a `USER_LEAVE` for the bot itself ends the connection.

The server passes on stream data without reading it, so a player can send any number of payloads that the bot can't read. For each uid and message type, the bot logs the first as one `WARNING` line, and then, every five seconds, a line with how many more it skipped.

Messages about a user or stream that the bot doesn't know are normal just after it joins, so it logs those at `DEBUG`.

Players send vehicle and character positions as `STREAM_DATA_DISCARDABLE`, but the server passes them on as `STREAM_DATA`. The bot therefore ignores `STREAM_DATA_DISCARDABLE`.

The bot sends its own position and the frames of a playback as `STREAM_DATA_DISCARDABLE` too. If an older frame of the stream is still in the server's queue for a player, the server replaces it with the new one, so the stream doesn't lag on a slow connection. `STREAM_DATA` is for data that must arrive, such as when a character gets into or out of a vehicle.

When a client sends its first stream data, the server sends it every client's `USER_INFO` and stream registrations, including its own. The bot ignores its own registrations, because they would replace streams that already have a position and rotation. The stream id in a registration's payload must equal the one in its header, and the bot skips a registration if they differ.

A server script can also change a client's rights later, and then send everyone that client's `USER_INFO`. The bot applies a `USER_INFO` about itself to its entry in the user registry, which is where `auth_status` reads its rights. It doesn't emit a `UserInfoEvent` for it. It keeps its own token and password, rather than those in the message.

The header of a `STREAM_UNREGISTER` names the stream to remove. `RoRnet.h` declares a 4-byte payload, `StreamUnRegister`, but the game sends none and doesn't read one that it receives. The bot ignores it too.

The server passes a `STREAM_UNREGISTER` on to every client that has sent stream data, its sender included. The bot ignores its own, because it removes the stream from its entry in the user registry when it unregisters it.

## Private messages

A 2.45 server returns a private message (`UTF8_PRIVCHAT`) to its sender, because it looks up the sender's id instead of the recipient's. The recipient gets nothing.

The server's `!say <uid> <text>` chat command reaches one player, who sees `Host(private): <text>`. The sender has to be a moderator or admin. The text can have at most 255 bytes, so never send more. The same limit applies to the reason of `!kick` and `!ban`.

## Chat text in the game

The game shows each chat message as an entry of its own, below the previous one. A newline inside a message also starts a new line. The game never wraps a line, so the end of a long one is outside the window. A color code applies until the next one or the end of the message.

`RoRClient.send_chat_lines` therefore sends one message for each line, with at most 100 characters of text. `ctx.reply()` and the announcements use it.

## Server commands

The server runs a public chat message (`UTF8_CHAT`) as a command, with the sender's rights, if its first character is `!`. It looks only at the start of the whole message. A `!` after a newline, a space, or a color code is ordinary text.

The server doesn't pass these messages on to the other clients, unless a server script says so. The bot's `command_prefix` therefore can't start with `!`.

A player can be named `!kick 5 x`, because the server accepts almost any name. So never start a chat message with text from a player, such as a name or a command's arguments. Put fixed text or a color code first.

This applies to each message that a text is split into. `split_chat_message` starts every message after the first with `| `. Commands for the server, such as `!kick` and `!say`, must stay in one message, so send them with `send_chat`.

## Authentication status

`AuthStatus` is a set of flags. A ranked admin has `ADMIN | RANKED`. Test for a permission with `&`, never with `==`, `is`, or `in`.

## Stream names

An actor stream's name is the truck filename. It can have a bundle prefix, in the form `BUNDLE:FILE.truck`, where the bundle is a ZIP file or folder in the game's mod cache. An example is `foo.zip:bar.truck`. The game added this form in [rigs-of-rods pull request 3171](https://github.com/RigsOfRods/rigs-of-rods/pull/3171), and upstream commits `28f277c` and `6a52f3f` handle it in the legacy bot. Split the name on the first `:`, as the game does.

A filename can start with a prefix from the mod repository: 40 hex digits and then `-` or `_`, or a short id such as `b6b0UID-`. Any other hyphen is part of the name, as in `semi-truck.truck`. The game ignores the case of the extension, and it also loads `.machine` files, which have no `ActorType`.

## Current stream

Players send three commands as data of their character stream:

| Command | When | Meaning |
|---|---|---|
| `POSITION` | About 10 times per second on foot, and never in a vehicle | The player is on foot |
| `ATTACH` | Once, when they get into a vehicle as the driver or a passenger | `source_id` is the uid of the player who spawned the vehicle, and `stream_id` is the vehicle's stream. The game never sets `position`, so ignore it |
| `DETACH` | Once, when they get out, or when the vehicle they're in is removed | The player is on foot. It has no fields |

- A player's current stream can belong to someone else. A passenger's stream points at the driver's vehicle, so look it up by both user id and stream id, with `UserRegistry.get_current_stream`.
- The vehicle can be missing: it isn't registered yet, or its owner removed it or left and the passenger's `DETACH` hasn't arrived.
- Players send the data of every vehicle that they spawned, also the parked ones. Vehicle data therefore doesn't show where its owner is.
- The server doesn't repeat an `ATTACH` for users who join later. If a player was already in a vehicle when the bot joined, the bot takes the first vehicle of theirs that sends data as the current stream, until they get in or out. A passenger who has no vehicle of their own has no current stream until then.
