"""Start or stop this worktree's local Rigs of Rods server.

Runs the server in Docker, or runs the Windows executable that the
`ROR_SERVER_EXE` environment variable points to. See `docs/testing.md`.
"""

# The commands are `docker`, `taskkill`, and the user's own executable.
# ruff: noqa: S603, S607

import argparse
import hashlib
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

HOST = '127.0.0.1'
PORTS = range(12000, 13000)
"""The ports that the bot's config accepts."""

PROTOCOL = b'RoRnet_2.45'
MSG_HELLO = 1025
HEADER = struct.Struct('<IiII')
START_TIMEOUT_SEC = 20
STOP_TIMEOUT_SEC = 10

ROOT = Path(__file__).resolve().parents[2]
RUN_DIR = ROOT / 'var' / 'ror-server'
"""The server's working directory. Git ignores it."""

PID_FILE = RUN_DIR / 'server.pid'
"""Written only when the server runs from an executable."""

IMAGE = 'ror-server-bot/ror-server'
CONTAINER = (
    'ror-server-'
    + hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:8]
)
"""Named after the worktree's path, so each worktree has its own."""


def parse_args() -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    start = commands.add_parser(
        'start',
        help='start the server, replacing the one this worktree has',
    )
    start.add_argument(
        '--port',
        type=int,
        help='port to listen on (default: a free one in 12000-12999)',
    )
    start.add_argument(
        '--password',
        type=config_value,
        help='password that clients need',
    )
    start.add_argument(
        '--ranked-only',
        action='store_true',
        help='reject users without an authentication status',
    )
    start.add_argument(
        '--max-clients',
        type=int,
        default=16,
        help='player limit, from 2 to 64 (default: %(default)s)',
    )
    start.add_argument(
        '--admin-token',
        type=user_token,
        help='user token of 40 characters to give admin rights to',
    )

    commands.add_parser('stop', help='stop the server')

    args = parser.parse_args()
    if args.command == 'start':
        if args.port is not None and args.port not in PORTS:
            start.error('--port must be from 12000 to 12999')
        # The server silently ignores a limit outside this range.
        if not 2 <= args.max_clients <= 64:
            start.error('--max-clients must be from 2 to 64')
    return args


def config_value(value: str) -> str:
    """Check that the server's config parser reads a value unchanged."""
    if (
        not value
        or value != value.strip()
        or not value.isprintable()
        or '=' in value
        or len(value.encode()) >= 250
    ):
        raise argparse.ArgumentTypeError(
            'must be 1 to 249 bytes, without "=" or surrounding spaces'
        )
    return value


def user_token(value: str) -> str:
    """Check that a token can match an entry in the authorization file."""
    if len(value) != 40 or not value.isascii() or not value.isalnum():
        raise argparse.ArgumentTypeError('must be 40 letters and digits')
    return value


def port_is_free(port: int) -> bool:
    """Check whether nothing listens on a port, on any interface."""
    with socket.socket() as sock:
        if sys.platform == 'win32':
            # Without this, Windows allows a bind next to another listener.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Without this, closed connections block the port for a minute.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('', port))
        except OSError:
            return False
    return True


def pick_port() -> int:
    """Pick a free port at random, so that parallel starts rarely clash."""
    for port in random.sample(PORTS, len(PORTS)):
        if port_is_free(port):
            return port
    sys.exit('No free port in 12000-12999.')


def own_port() -> int | None:
    """Get the port that this worktree's server was last started on.

    :return: The port, or None if the config doesn't name one.
    """
    config = RUN_DIR / 'server.cfg'
    if not config.exists():
        return None
    for line in config.read_text(encoding='utf-8').splitlines():
        key, _, value = line.partition(' = ')
        if key == 'port' and value.isdecimal():
            return int(value)
    return None


def write_config(args: argparse.Namespace, port: int) -> None:
    """Write the server's files to an empty run directory."""
    if RUN_DIR.exists():
        shutil.rmtree(RUN_DIR)
    RUN_DIR.mkdir(parents=True)

    config = {
        'name': 'Local_Test_Server',
        'mode': 'lan',
        'foreground': 'y',
        'port': port,
        'slots': args.max_clients,
        'ranked-only': 'y' if args.ranked_only else 'n',
        # Even in LAN mode, the server sends each user's name and token to
        # the public server list. Send that request to an address that can't
        # answer. Not 127.0.0.1, where this machine may run a web server.
        'serverlist-host': '0.0.0.0',  # noqa: S104
    }
    if args.password:
        config['password'] = args.password
    (RUN_DIR / 'server.cfg').write_text(
        ''.join(f'{key} = {value}\n' for key, value in config.items()),
        encoding='utf-8',
    )

    auth = f'1 {args.admin_token}\n' if args.admin_token else ''
    (RUN_DIR / 'server.auth').write_text(auth, encoding='utf-8')


def start_container(port: int) -> None:
    """Build the image if needed, and start the container."""
    print(
        'Building the image. The first build can take a minute or two.',
        flush=True,
    )
    subprocess.run(
        ['docker', 'build', '--quiet', '--tag', IMAGE, Path(__file__).parent],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    command = [
        'docker', 'run', '--detach',
        '--name', CONTAINER,
        '--publish', f'{HOST}:{port}:{port}',
        '--volume', f'{RUN_DIR}:/data',
    ]
    if sys.platform != 'win32':
        # Keep the files that the server writes removable by this user.
        command += ['--user', f'{os.getuid()}:{os.getgid()}']
    subprocess.run(
        [*command, IMAGE, '-config-file', 'server.cfg'],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def start_executable(executable: str) -> None:
    """Start the Windows executable in the background."""
    # `start` checks this too. Here it tells mypy to skip the rest on Linux,
    # where `CREATE_NO_WINDOW` doesn't exist.
    if sys.platform != 'win32':
        raise NotImplementedError

    process = subprocess.Popen(
        [executable, '-config-file', 'server.cfg'],
        cwd=RUN_DIR,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    PID_FILE.write_text(f'{process.pid} {Path(executable).name}')


def say_hello(port: int) -> bytes | None:
    """Send `HELLO` to the server.

    :param port: The server's port.
    :return: The server's protocol version, or None without an answer.
    """
    try:
        with socket.create_connection((HOST, port), timeout=2) as sock:
            sock.sendall(HEADER.pack(MSG_HELLO, 0, 0, len(PROTOCOL)))
            sock.sendall(PROTOCOL)
            with sock.makefile('rb') as stream:
                header = stream.read(HEADER.size)
                if len(header) < HEADER.size:
                    return None
                message_type, _, _, size = HEADER.unpack(header)
                payload = stream.read(size)
    except OSError:
        return None

    if message_type != MSG_HELLO:
        return f'none (message type {message_type})'.encode()
    # The answer starts with the protocol version, in 20 bytes.
    return payload[:20].split(b'\0', 1)[0]


def start(args: argparse.Namespace) -> None:
    """Start the server, and wait until it answers."""
    executable = os.environ.get('ROR_SERVER_EXE')
    if executable:
        if sys.platform != 'win32':
            sys.exit('ROR_SERVER_EXE works only on Windows.')
        if not Path(executable).is_file():
            sys.exit('ROR_SERVER_EXE does not point to a file.')

    port = args.port or pick_port()
    # Check before stopping the server, so that a failed start keeps it.
    if port != own_port() and not port_is_free(port):
        sys.exit(f'Port {port} is in use.')
    stop()
    # The server's own port may still be taken, if the server wasn't running.
    if not port_is_free(port):
        sys.exit(f'Port {port} is in use.')
    write_config(args, port)

    if executable:
        start_executable(str(Path(executable).resolve()))
    else:
        start_container(port)

    deadline = time.monotonic() + START_TIMEOUT_SEC
    while (version := say_hello(port)) is None:
        if time.monotonic() > deadline:
            stop()
            sys.exit(f'The server did not answer. See {RUN_DIR}.')
        time.sleep(0.2)
    if version != PROTOCOL:
        stop()
        sys.exit(
            f'Expected protocol {PROTOCOL.decode()}, '
            f'got {version.decode(errors="replace")}.'
        )

    print(f'Server with {PROTOCOL.decode()} running at {HOST}:{port}')
    print(f'Log: {RUN_DIR / "server.log"}')


def stop() -> bool:
    """Stop this worktree's server, however it was started.

    :return: Whether there was one.
    """
    return stop_executable() or stop_container()


def stop_executable() -> bool:
    """Stop the server if it runs from an executable, and wait for that.

    :return: Whether there was one.
    """
    if not PID_FILE.exists():
        return False

    pid, name = PID_FILE.read_text().split(' ', 1)
    # Windows reuses process ids, so match the name as well.
    filters = ['/FI', f'PID eq {pid}', '/FI', f'IMAGENAME eq {name}']

    def is_running() -> bool:
        result = subprocess.run(
            ['tasklist', '/NH', '/FO', 'CSV', *filters],
            check=True,
            stdout=subprocess.PIPE,
        )
        return f'"{pid}"'.encode() in result.stdout

    was_running = is_running()
    if was_running:
        subprocess.run(
            ['taskkill', '/F', *filters],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        # Until the process is gone, it holds its port and its log.
        deadline = time.monotonic() + STOP_TIMEOUT_SEC
        while is_running():
            if time.monotonic() > deadline:
                sys.exit(f'Process {pid} did not stop.')
            time.sleep(0.1)
    PID_FILE.unlink()
    return was_running


def stop_container() -> bool:
    """Stop and remove the server's container.

    :return: Whether there was one.
    """
    # Docker is optional for someone who uses an executable.
    optional = bool(os.environ.get('ROR_SERVER_EXE'))
    if optional and not shutil.which('docker'):
        return False

    result = subprocess.run(
        [
            'docker', 'ps', '--all', '--quiet',
            '--filter', f'name=^{CONTAINER}$',
        ],
        check=not optional,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if optional else None,
    )
    if not result.stdout.strip():
        return False

    for command in ('stop', 'rm'):
        subprocess.run(
            ['docker', command, CONTAINER],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return True


def main() -> None:
    """Run the command."""
    args = parse_args()
    try:
        if args.command == 'start':
            start(args)
        else:
            print('Server stopped.' if stop() else 'No server was running.')
    except subprocess.CalledProcessError as e:
        sys.exit(f'{e.cmd[0]} failed with exit code {e.returncode}.')
    except FileNotFoundError as e:
        sys.exit(f'{e}. Is Docker installed?')


if __name__ == '__main__':
    main()
