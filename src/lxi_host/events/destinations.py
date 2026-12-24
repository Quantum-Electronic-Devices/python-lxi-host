"""The text with which users choose who gets an event (LXI Device Specification 1.6.2, 6.4.6)."""

import re
from typing import NamedTuple

DEFAULT_PORT = 5044

_DESTINATION = re.compile(
    r"(?P<host>\[[^\]\s]+\]|[^\[\]:/\s]+)?(:(?P<port>[0-9]{1,5}))?(/(?P<name>[!-.0-~]+))?"
)


class Destination(NamedTuple):
    host: str | None
    """None for the device itself."""
    port: int
    name: str | None
    """The name that the event has there, or None if it stays the same."""

    @property
    def is_multicast(self) -> bool:
        return self.host is not None and self.host.upper() == "ALL"


def parse_destinations(path: str) -> list[Destination]:
    """Parse something like "ALL/LAN0,192.168.1.2:5044". Raise a ValueError if it is not valid."""
    destinations = []
    for text in path.split(","):
        match = _DESTINATION.fullmatch(text.strip())
        if match is None or not text.strip():
            raise ValueError(f"{text.strip()!r} is not a destination for events")
        host, port, name = match["host"], int(match["port"] or DEFAULT_PORT), match["name"]
        if not 0 < port < 1 << 16 or (match["port"] and host is None):
            raise ValueError(f"{text.strip()!r} has no valid host and port")
        destinations.append(Destination(host and host.strip("[]"), port, name))
    return destinations
