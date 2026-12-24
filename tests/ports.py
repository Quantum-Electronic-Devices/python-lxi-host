"""Ports for the tests that use TCP and UDP with the same number."""

import random
import socket

_PORTS = range(20000, 60000)


def find_port(address: str) -> int:
    """Return a port that is free for both.

    Windows blocks 200 ports in a row for UDP, and hands out the ports for TCP one after the other.
    So don't let the system choose, because all attempts could end up in the blocked ones.
    """
    for port in random.sample(_PORTS, 100):
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp,
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp,
        ):
            try:
                tcp.bind((address, port))
                udp.bind((address, port))
            except OSError:
                continue
            return port
    raise OSError("no port is free for TCP and UDP")
