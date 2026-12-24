"""The commands that enable protected commands with a password (SCPI-99, chapter 21.15)."""

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from .errors import ScpiError
from .parameters import Text

if TYPE_CHECKING:
    from .instrument import Context, Instrument


def add_password_commands(
    instrument: "Instrument",
    check_password: Callable[[str], Awaitable[bool]],
    change_password: Callable[[str], Awaitable[None]] | None,
) -> None:
    async def check(password: str) -> None:
        if not await check_password(password):
            raise ScpiError(-221, "wrong password")

    @instrument.command("SYSTem:PASSword[:CENable]", Text(), ignores_lock=True)
    async def enable(context: "Context", password: str) -> None:
        await check(password)
        instrument.unlocked_clients.add(context.status)

    @instrument.command("SYSTem:PASSword:CDISable", Text(), ignores_lock=True)
    async def disable(context: "Context", password: str) -> None:
        await check(password)
        instrument.unlocked_clients.discard(context.status)

    @instrument.command("SYSTem:PASSword[:CENable]:STATe?")
    async def is_enabled(context: "Context") -> bool:
        return context.status in instrument.unlocked_clients

    if change_password is None:
        return

    @instrument.command("SYSTem:PASSword:NEW", Text(), Text())
    async def change(context: "Context", password: str, new_password: str) -> None:
        await check(password)
        await change_password(new_password)
