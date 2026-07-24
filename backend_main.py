"""Entry point for the private backend bundled inside the macOS application."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
from typing import BinaryIO, Protocol


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--handshake-nonce", required=True)
    arguments = parser.parse_args()
    if not 0 <= arguments.port <= 65535:
        raise SystemExit("invalid loopback port")
    if (
        len(arguments.handshake_nonce) != 64
        or any(
            character not in "0123456789abcdef"
            for character in arguments.handshake_nonce
        )
    ):
        raise SystemExit("invalid handshake nonce")
    return arguments


def _read_session_token() -> str:
    raw = sys.stdin.buffer.readline(513)
    if len(raw) > 512:
        raise SystemExit("session token is too long")
    try:
        token = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise SystemExit("invalid session token") from None
    if len(token) < 32 or any(character in token for character in "\r\n\x00"):
        raise SystemExit("invalid session token")
    return token


def _bind_loopback_socket(port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind(("127.0.0.1", port))
        listener.listen(2048)
        listener.set_inheritable(False)
    except BaseException:
        listener.close()
        raise
    return listener


class _UvicornServer(Protocol):
    should_exit: bool


def _watch_control_pipe(
    server: _UvicornServer,
    control_pipe: BinaryIO | None = None,
) -> None:
    pipe = control_pipe or sys.stdin.buffer
    try:
        while pipe.read(4096):
            # stdin is intentionally a one-way lifetime channel after the first
            # token line. Its contents do not carry commands or credentials.
            pass
    finally:
        server.should_exit = True


def _announce_ready(*, nonce: str, port: int) -> None:
    message = json.dumps(
        {"type": "ready", "nonce": nonce, "port": port},
        separators=(",", ":"),
    )
    sys.stdout.write(message + "\n")
    sys.stdout.flush()


def main() -> None:
    arguments = _arguments()
    session_token = _read_session_token()

    import uvicorn

    from trading_app.api import create_app

    application = create_app(session_token=session_token)
    listener = _bind_loopback_socket(arguments.port)
    actual_host, actual_port = listener.getsockname()[:2]
    if actual_host != "127.0.0.1":
        listener.close()
        raise SystemExit("backend is not bound to loopback")

    config = uvicorn.Config(
        application,
        loop="asyncio",
        http="h11",
        ws="none",
        log_level="warning",
        access_log=False,
        server_header=False,
        date_header=False,
    )
    server = uvicorn.Server(config)
    control_watcher = threading.Thread(
        target=_watch_control_pipe,
        args=(server,),
        name="gui-control-pipe",
        daemon=True,
    )
    control_watcher.start()
    _announce_ready(nonce=arguments.handshake_nonce, port=actual_port)
    try:
        server.run(sockets=[listener])
    finally:
        listener.close()


if __name__ == "__main__":
    main()
