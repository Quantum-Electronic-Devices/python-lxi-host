"""The log of events that clients can read (LXI Event Log Extended Function 1.0, chapter 6.7)."""

from collections import deque
from collections.abc import Callable

_NANOSECONDS = 10**9


class EventLog:
    """Keeps the last events until a client reads them. Each entry can be read once."""

    def __init__(
        self,
        clock: Callable[[], int] | None = None,
        *,
        size: int = 1024,
        is_overwriting: bool = True,
    ) -> None:
        """The clock returns the time of IEEE 1588 in nanoseconds. Without one, all times are 0.

        If the log is full, a new entry replaces the oldest one. If it is not overwriting, the new
        entry is dropped instead. LXI requires that users can choose this, and that they can turn
        the log off.
        """
        if size < 1:
            raise ValueError("The log needs room for an entry")
        self._clock = clock
        self._size = size
        self._entries: deque[str] = deque()
        self._missed = 0
        self.is_overwriting = is_overwriting
        self.is_enabled = True

    def add(self, text: str) -> None:
        """Log that something has just happened."""
        if not self.is_enabled:
            return
        is_full = len(self._entries) == self._size
        if not self.is_overwriting and not is_full and self._missed:
            # There is room again, so this is the place where entries are missing
            self._entries += self._take_notice()
            is_full = len(self._entries) == self._size
        if is_full:
            self._missed += 1
            if not self.is_overwriting:
                return
            self._entries.popleft()
        seconds, nanoseconds = divmod(0 if self._clock is None else self._clock(), _NANOSECONDS)
        self._entries.append(f"{seconds}.{nanoseconds:09} {' '.join(text.split())}")

    def read(self, count: int | None = None) -> list[str]:
        """Remove the oldest entries from the log and return them. By default, these are all.

        If entries were missed, one of the returned ones tells how many. It is where they were.
        """
        if count is not None and count < 1:
            raise ValueError("At least one entry must be read")
        entries: list[str] = []
        limit = len(self._entries) + 1 if count is None else count
        if self.is_overwriting:
            entries += self._take_notice()
        while self._entries and len(entries) < limit:
            entries.append(self._entries.popleft())
        if len(entries) < limit:
            entries += self._take_notice()
        return entries

    def clear(self) -> None:
        self._entries.clear()
        self._missed = 0

    def _take_notice(self) -> list[str]:
        missed, self._missed = self._missed, 0
        return [f"The log was full, {missed} missed"] if missed else []
