"""What a device tells about its clock of IEEE 1588 (PTP)."""

from dataclasses import dataclass
from enum import StrEnum

from .clock import NANOSECONDS


class ClockState(StrEnum):
    """What the clock does in the network, with the names of LXI."""

    MASTER = "Master"
    SLAVE = "Slave"
    FAULTY = "Faulty"
    DISABLED = "Disabled"
    PASSIVE = "Passive"
    UNCALIBRATED = "Uncalibrated"
    OTHER = "Other"


@dataclass(frozen=True)
class ClockStatus:
    """What the web pages show (LXI Clock Synchronization Extended Function 1.1, 3.2.13)."""

    time: int
    """Nanoseconds since the start of 1970 in TAI, the time scale of IEEE 1588."""
    state: ClockState
    grandmaster: str
    """The hostname, IP address or MAC address of the clock that all others follow."""
    parent: str
    """The same for the clock that this one follows. This is its own if it is the master."""
    traceability: str = ""
    """Where the grandmaster has its time from, such as GPS, NTP or HAND_SET."""
    variance: float | None = None
    """How much the parent varies, in square nanoseconds. None if this is not known."""
    source: str = "IEEE 1588 PTP"
    """The clock that the device uses."""
    domain: int = 0
    version: int = 2

    @property
    def time_text(self) -> str:
        """The time in seconds, as LXI wants to show it."""
        seconds, nanoseconds = divmod(self.time, NANOSECONDS)
        return f"{seconds}.{nanoseconds:09}"
