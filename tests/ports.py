"""Ports for the tests that use TCP and UDP with the same number."""

import socket


def find_port(address: str) -> int:
    """Return a port that is free for both.

    If the system chooses a port for TCP, UDP can still be blocked there. This happens on Windows.
    """
    for _ in range(100):
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp,
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp,
        ):
            tcp.bind((address, 0))
            port: int = tcp.getsockname()[1]
            try:
                udp.bind((address, port))
            except OSError:
                continue
            return port
    raise OSError("no port is free for TCP and UDP")
