"""The commands with which one client locks the instrument (SCPI-99, chapter 21.14)."""

from typing import TYPE_CHECKING

from .parameters import Word

if TYPE_CHECKING:
    from .instrument import Context, Instrument


def add_lock_commands(instrument: "Instrument") -> None:
    @instrument.command("SYSTem:LOCK:REQuest?")
    async def request(context: "Context") -> bool:
        if instrument.lock_owner is None:
            instrument.lock_owner = context.status
        return instrument.lock_owner is context.status

    # Without the lock, this has no effect and is not an error
    @instrument.command("SYSTem:LOCK:RELease", ignores_lock=True)
    async def release(context: "Context") -> None:
        if instrument.lock_owner is context.status:
            instrument.lock_owner = None

    @instrument.command("SYSTem:LOCK:OWNer?")
    async def owner(context: "Context") -> Word:
        return Word("NONE" if instrument.lock_owner is None else "REMote")
